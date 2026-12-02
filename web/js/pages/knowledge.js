import { api } from '../api.js';
import { getPageRoot } from '../components/shell.js';
import { openKnowledgeForm } from '../components/knowledgeForm.js';
import { confirmDialog } from '../components/confirm.js';
import { toast } from '../components/toast.js';
import { skeletonRows, spinnerHtml } from '../components/spinner.js';
import { icon } from '../components/icons.js';
import { escapeHtml, formatTime, truncate, debounce } from '../utils.js';

let items = [];
let keyword = '';
let category = '';
let status = '';
let loading = true;
let error = '';

function filtered() {
  return items.filter((item) => {
    const text = `${item.question} ${item.answer} ${(item.aliases || []).join(' ')} ${(item.keywords || []).join(' ')}`.toLowerCase();
    if (keyword && !text.includes(keyword.toLowerCase())) return false;
    if (category && item.category !== category) return false;
    if (status === 'enabled' && !item.enabled) return false;
    if (status === 'disabled' && item.enabled) return false;
    return true;
  });
}

function rowHtml(item) {
  const aliases = (item.aliases || []).map((alias) => `<span class="chip">${escapeHtml(alias)}</span>`).join('');
  return `
    <tr>
      <td data-label="标准问法">
        <div class="knowledge-question-cell">
          ${item.image ? `<img class="knowledge-thumb" src="${escapeHtml(item.image)}" alt="" loading="lazy" />` : ''}
          <div>
            <strong>${escapeHtml(item.question)}</strong>
            <div class="field-hint">
              ${escapeHtml(item.id)}
              ${item.product_id ? `<span class="badge badge-info">商品 ${escapeHtml(item.product_id)}</span>` : ''}
            </div>
          </div>
        </div>
      </td>
      <td data-label="分类"><span class="badge">${escapeHtml(item.category)}</span></td>
      <td data-label="别名">${aliases || '<span class="field-hint">无</span>'}</td>
      <td data-label="回答"><div class="col-answer"><span>${escapeHtml(item.answer)}</span></div></td>
      <td data-label="状态"><span class="badge ${item.enabled ? 'badge-success' : 'badge-warning'}">${item.enabled ? '启用' : '停用'}</span></td>
      <td data-label="更新">${escapeHtml(formatTime(item.updated_at))}</td>
      <td data-label="操作">
        <div class="cell-actions">
          <button class="icon-btn" type="button" data-toggle="${escapeHtml(item.id)}" title="${item.enabled ? '停用' : '启用'}" aria-label="切换启用状态">${icon('check')}</button>
          <button class="icon-btn" type="button" data-edit="${escapeHtml(item.id)}" title="编辑" aria-label="编辑">${icon('edit')}</button>
          <button class="icon-btn" type="button" data-delete="${escapeHtml(item.id)}" title="删除" aria-label="删除">${icon('trash')}</button>
        </div>
      </td>
    </tr>
  `;
}

function renderTable(root) {
  const body = root.querySelector('#knowledge-body');
  if (!body) return;
  if (loading) {
    body.innerHTML = skeletonRows();
    return;
  }
  if (error) {
    body.innerHTML = `
      <tr><td colspan="7">
        <div class="alert alert-error">
          <span>${escapeHtml(error)}</span>
          <button class="btn btn-sm" type="button" id="retry-load">重试</button>
        </div>
      </td></tr>
    `;
    return;
  }
  const rows = filtered();
  if (!rows.length) {
    body.innerHTML = `
      <tr><td colspan="7">
        <div class="empty-state">
          <strong>没有符合条件的知识</strong>
          <span>可以调整筛选条件，或新增一条知识。</span>
        </div>
      </td></tr>
    `;
    return;
  }
  body.innerHTML = rows.map(rowHtml).join('');
}

function renderFilters(root) {
  const select = root.querySelector('#filter-category');
  if (!select) return;
  const current = select.value;
  const categories = [...new Set(items.map((item) => item.category).filter(Boolean))].sort();
  select.innerHTML = `<option value="">全部分类</option>${categories
    .map((name) => `<option value="${escapeHtml(name)}"${name === current ? ' selected' : ''}>${escapeHtml(name)}</option>`)
    .join('')}`;
  const count = root.querySelector('#knowledge-count');
  if (count) count.textContent = `${filtered().length} / ${items.length} 条`;
}

async function load(root) {
  loading = true;
  error = '';
  renderTable(root);
  try {
    items = await api.listKnowledge();
  } catch (err) {
    error = err.message;
  } finally {
    loading = false;
    renderFilters(root);
    renderTable(root);
  }
}

function bind(root) {
  root.querySelector('#knowledge-search')?.addEventListener('input', debounce((event) => {
    keyword = event.target.value.trim();
    renderTable(root);
    renderFilters(root);
  }, 180));

  root.querySelector('#filter-category')?.addEventListener('change', (event) => {
    category = event.target.value;
    renderTable(root);
    renderFilters(root);
  });

  root.querySelector('#filter-status')?.addEventListener('change', (event) => {
    status = event.target.value;
    renderTable(root);
    renderFilters(root);
  });

  root.querySelector('#knowledge-add')?.addEventListener('click', () => {
    openKnowledgeForm(null, () => load(root));
  });

  root.querySelector('#knowledge-reload')?.addEventListener('click', async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    button.innerHTML = '<span class="spinner"></span><span>同步中</span>';
    try {
      await api.reloadKnowledge();
      toast('知识库已重新加载', 'success');
      await load(root);
    } catch (err) {
      toast(err.message, 'error');
    } finally {
      button.disabled = false;
      button.innerHTML = `${icon('refresh')}<span>同步索引</span>`;
    }
  });

  root.querySelector('#knowledge-body')?.addEventListener('click', async (event) => {
    if (event.target.closest('#retry-load')) {
      await load(root);
      return;
    }
    const editId = event.target.closest('[data-edit]')?.dataset.edit;
    if (editId) {
      const item = items.find((entry) => entry.id === editId);
      if (item) openKnowledgeForm(item, () => load(root));
      return;
    }
    const deleteId = event.target.closest('[data-delete]')?.dataset.delete;
    if (deleteId) {
      const item = items.find((entry) => entry.id === deleteId);
      const ok = await confirmDialog({
        title: '删除知识', message: `确定删除「${truncate(item?.question || deleteId, 24)}」吗？此操作不可恢复。`,
        confirmText: '删除', danger: true,
      });
      if (!ok) return;
      try {
        await api.deleteKnowledge(deleteId);
        toast('知识已删除', 'success');
        await load(root);
      } catch (err) {
        toast(err.message, 'error');
      }
      return;
    }
    const toggleId = event.target.closest('[data-toggle]')?.dataset.toggle;
    if (toggleId) {
      const item = items.find((entry) => entry.id === toggleId);
      if (!item) return;
      try {
        await api.updateKnowledge(toggleId, { ...item, enabled: !item.enabled });
        toast(item.enabled ? '已停用' : '已启用', 'success');
        await load(root);
      } catch (err) {
        toast(err.message, 'error');
      }
    }
  });
}

export function render() {
  const root = getPageRoot();
  root.innerHTML = `
    <div class="page-header">
      <div>
        <h1>知识库管理</h1>
        <p>维护客服回答所依据的标准问法、别名与答案。修改后索引会自动重建。</p>
      </div>
      <div style="display:flex;gap:8px;flex-wrap:wrap">
        <button class="btn" type="button" id="knowledge-reload">${icon('refresh')}<span>同步索引</span></button>
        <button class="btn btn-primary" type="button" id="knowledge-add">${icon('plus')}<span>新增知识</span></button>
      </div>
    </div>
    <div class="card">
      <div class="card-header">
        <strong>知识条目</strong>
        <span class="badge" id="knowledge-count">加载中…</span>
      </div>
      <div class="card-body">
        <div class="toolbar">
          <input class="input" id="knowledge-search" placeholder="搜索问题、答案或关键词" aria-label="搜索知识" />
          <select class="select" id="filter-category" aria-label="按分类筛选"><option value="">全部分类</option></select>
          <select class="select" id="filter-status" aria-label="按状态筛选">
            <option value="">全部状态</option>
            <option value="enabled">已启用</option>
            <option value="disabled">已停用</option>
          </select>
          <span class="toolbar-spacer"></span>
          <span class="field-hint">点击表格操作图标可编辑、启停或删除</span>
        </div>
        <div class="table-wrap">
          <table class="table knowledge-table">
            <thead>
              <tr>
                <th>标准问法</th><th>分类</th><th>别名</th><th>回答</th><th>状态</th><th>更新</th><th>操作</th>
              </tr>
            </thead>
            <tbody id="knowledge-body"></tbody>
          </table>
        </div>
      </div>
    </div>
  `;
  bind(root);
  load(root);
  let prefill = '';
  try {
    prefill = sessionStorage.getItem('kb:prefill-gap') || '';
    if (prefill) sessionStorage.removeItem('kb:prefill-gap');
  } catch (_) {
    prefill = '';
  }
  if (prefill) {
    openKnowledgeForm(
      { question: prefill },
      () => load(root),
    );
  }
}
