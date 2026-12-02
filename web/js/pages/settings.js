import { api } from '../api.js';
import { getPageRoot } from '../components/shell.js';
import { icon } from '../components/icons.js';
import { spinnerHtml } from '../components/spinner.js';
import { toast } from '../components/toast.js';
import { escapeHtml, setFieldError, validate, validators } from '../utils.js';

let config = null;
let llmStatus = null;
let loading = true;
let error = '';

const rules = {
  top_k: [validators.required('请填写 top_k'), validators.integer('必须是整数'), validators.numberRange(1, 20)],
  min_score: [validators.required('请填写 min_score'), validators.numberRange(0, 1)],
  min_confidence: [validators.required('请填写 min_confidence'), validators.numberRange(0, 1)],
  high_confidence: [validators.required('请填写 high_confidence'), validators.numberRange(0, 1)],
  context_max_turns: [validators.integer('必须是整数'), validators.numberRange(0, 10)],
  fallback_text: [validators.required('请填写兜底回复')],
};

function field(name, label, type, value, hint = '') {
  const input = type === 'textarea'
    ? `<textarea class="textarea" name="${name}" id="cfg-${name}">${escapeHtml(value)}</textarea>`
    : `<input class="input" name="${name}" id="cfg-${name}" type="${type}" value="${escapeHtml(String(value))}" />`;
  return `
    <div class="field" data-field="${name}">
      <label class="field-label" for="cfg-${name}">${escapeHtml(label)}</label>
      ${input}
      ${hint ? `<div class="field-hint">${escapeHtml(hint)}</div>` : ''}
      <div class="field-error"></div>
    </div>
  `;
}

function formHtml(values) {
  return `
    <form id="settings-form" novalidate>
      <div id="settings-alert"></div>
      <div style="display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:0 16px">
        ${field('top_k', '候选数量 top_k', 'number', values.top_k, '每次检索返回的最大候选数，1-20')}
        ${field('context_max_turns', '上下文轮数', 'number', values.context_max_turns, '短追问时拼接的历史轮数，0-10')}
        ${field('min_score', '最低原始分 min_score', 'number', values.min_score, '低于此分的候选直接丢弃，0-1')}
        ${field('min_confidence', '兜底阈值 min_confidence', 'number', values.min_confidence, '低于此置信度走兜底回复，0-1')}
        ${field('high_confidence', '高置信阈值 high_confidence', 'number', values.high_confidence, '低于此值但已命中时附转人工提示，0-1')}
      </div>
      ${field('fallback_text', '兜底回复', 'textarea', values.fallback_text, '未找到可靠答案时展示给用户')}
      ${field('handoff_hint', '转人工提示', 'textarea', values.handoff_hint, '低置信度命中时附加在回答之后')}
      <div class="settings-llm">
        <label class="checkbox-row">
          <input type="checkbox" name="llm_enabled" ${values.llm_enabled === false ? '' : 'checked'} />
          <span>启用大模型润色（只改写已命中的知识答案，不自由编造）</span>
        </label>
        <div class="field-hint">
          ${llmStatus?.configured
            ? `已检测到 API Key，模型 ${escapeHtml(llmStatus.model)}`
            : '未检测到 KB_LLM_API_KEY：开启后会自动使用多知识源合成，不影响规则回答'}
        </div>
      </div>
      <div class="settings-actions">
        <button class="btn btn-primary" type="submit" id="settings-save">${icon('check')}<span>保存设置</span></button>
        <button class="btn" type="button" id="settings-reset">${icon('refresh')}<span>重新加载</span></button>
      </div>
    </form>
  `;
}

function renderBody(root) {
  const target = root.querySelector('#settings-body');
  if (!target) return;
  if (loading) {
    target.innerHTML = `<div class="card"><div class="card-body">${spinnerHtml('正在读取配置…')}</div></div>`;
    return;
  }
  if (error || !config) {
    target.innerHTML = `
      <div class="alert alert-error">
        <span>${escapeHtml(error || '配置读取失败')}</span>
        <button class="btn btn-sm" type="button" id="settings-retry">重试</button>
      </div>
    `;
    return;
  }
  target.innerHTML = `
    <div class="settings-grid">
      <section class="card">
        <div class="card-header"><strong>匹配与回复参数</strong><span class="badge badge-info">config.json</span></div>
        <div class="card-body">${formHtml(config)}</div>
      </section>
      <aside class="card">
        <div class="card-header"><strong>当前配置</strong></div>
        <div class="card-body">
          <pre class="settings-value">${escapeHtml(JSON.stringify(config, null, 2))}</pre>
          <hr style="border:0;border-top:1px solid var(--border);margin:16px 0" />
          <h3>配置说明</h3>
          <ul class="help-list" style="margin-top:8px">
            <li>阈值越高越保守，更容易走兜底。</li>
            <li>high_confidence 应不低于 min_confidence。</li>
            <li>保存后写入本子目录的 config.json，并立即重建检索索引。</li>
          </ul>
        </div>
      </aside>
    </div>
  `;
  bindForm(root);
}

async function load(root) {
  loading = true;
  error = '';
  renderBody(root);
  try {
    const [configResult, llmResult] = await Promise.allSettled([
      api.getConfig(), api.llmStatus(),
    ]);
    if (configResult.status === 'fulfilled') config = configResult.value;
    else throw configResult.reason;
    llmStatus = llmResult.status === 'fulfilled' ? llmResult.value : null;
  } catch (err) {
    error = err.message;
  } finally {
    loading = false;
    renderBody(root);
  }
}

function bindForm(root) {
  const form = root.querySelector('#settings-form');
  if (!form) return;

  form.addEventListener('input', (event) => {
    if (event.target.name) setFieldError(root, event.target.name, '');
  });

  root.querySelector('#settings-reset')?.addEventListener('click', () => load(root));

  form.addEventListener('submit', async (event) => {
    event.preventDefault();
    const data = new FormData(form);
    const values = {
      top_k: String(data.get('top_k') || '').trim(),
      min_score: String(data.get('min_score') || '').trim(),
      min_confidence: String(data.get('min_confidence') || '').trim(),
      high_confidence: String(data.get('high_confidence') || '').trim(),
      context_max_turns: String(data.get('context_max_turns') || '').trim(),
      fallback_text: String(data.get('fallback_text') || '').trim(),
      handoff_hint: String(data.get('handoff_hint') || '').trim(),
      llm_enabled: data.get('llm_enabled') === 'on',
    };
    const errors = validate(values, rules);
    if (!errors.high_confidence && Number(values.high_confidence) < Number(values.min_confidence)) {
      errors.high_confidence = '高置信阈值不能低于兜底阈值';
    }
    Object.entries(errors).forEach(([name, message]) => setFieldError(root, name, message));
    if (Object.keys(errors).length) {
      toast('请先修正表单中的错误', 'error');
      return;
    }

    const payload = {
      top_k: Number(values.top_k),
      min_score: Number(values.min_score),
      min_confidence: Number(values.min_confidence),
      high_confidence: Number(values.high_confidence),
      context_max_turns: Number(values.context_max_turns),
      fallback_text: values.fallback_text,
      handoff_hint: values.handoff_hint,
      llm_enabled: values.llm_enabled,
    };
    const button = root.querySelector('#settings-save');
    button.disabled = true;
    button.innerHTML = '<span class="spinner"></span><span>保存中…</span>';
    try {
      config = await api.saveConfig(payload);
      toast('设置已保存并生效', 'success');
      renderBody(root);
    } catch (err) {
      const alert = root.querySelector('#settings-alert');
      if (alert) alert.innerHTML = `<div class="alert alert-error">${escapeHtml(err.message)}</div>`;
      toast(err.message, 'error');
    } finally {
      if (button.isConnected) {
        button.disabled = false;
        button.innerHTML = `${icon('check')}<span>保存设置</span>`;
      }
    }
  });
}

export function render() {
  const root = getPageRoot();
  root.innerHTML = `
    <div class="page-header">
      <div>
        <h1>系统设置</h1>
        <p>调整检索阈值和回复话术，保存后立即生效。</p>
      </div>
    </div>
    <div id="settings-body"></div>
  `;
  if (!root.dataset.settingsBound) {
    root.dataset.settingsBound = '1';
    root.addEventListener('click', (event) => {
      if (event.target.closest('#settings-retry')) load(root);
    });
  }
  load(root);
}
