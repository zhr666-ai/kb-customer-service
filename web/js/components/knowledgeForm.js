import { api } from '../api.js';
import { escapeHtml, splitList, validate, validators, setFieldError } from '../utils.js';
import { openModal } from './modal.js';
import { toast } from './toast.js';

const rules = {
  question: [validators.required('请填写标准问法'), validators.maxLength(80)],
  answer: [validators.required('请填写回答内容'), validators.maxLength(600)],
  category: [validators.required('请填写分类'), validators.maxLength(30)],
  priority: [validators.integer('优先级必须是整数')],
};

function formHtml(item) {
  return `
    <form id="knowledge-form" novalidate>
      <div id="form-alert"></div>
      <div class="field" data-field="question">
        <label class="field-label" for="kf-question">标准问法<span class="required">*</span></label>
        <input class="input" id="kf-question" name="question" maxlength="80"
               value="${escapeHtml(item?.question || '')}" placeholder="例如：如何申请退货？" />
        <div class="field-error"></div>
      </div>
      <div class="field" data-field="answer">
        <label class="field-label" for="kf-answer">回答内容<span class="required">*</span></label>
        <textarea class="textarea" id="kf-answer" name="answer" maxlength="600"
                  placeholder="填写客服应给出的答案">${escapeHtml(item?.answer || '')}</textarea>
        <div class="field-error"></div>
      </div>
      <div class="field" data-field="aliases">
        <label class="field-label" for="kf-aliases">用户别名</label>
        <input class="input" id="kf-aliases" name="aliases"
               value="${escapeHtml((item?.aliases || []).join('，'))}"
               placeholder="用逗号分隔，例如：怎么退货，退货流程" />
        <div class="field-hint">多个说法用中文或英文逗号分隔</div>
        <div class="field-error"></div>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px">
        <div class="field" data-field="category">
          <label class="field-label" for="kf-category">分类<span class="required">*</span></label>
          <input class="input" id="kf-category" name="category" maxlength="30"
                 value="${escapeHtml(item?.category || '通用')}" />
          <div class="field-error"></div>
        </div>
        <div class="field" data-field="priority">
          <label class="field-label" for="kf-priority">优先级</label>
          <input class="input" id="kf-priority" name="priority" type="number" step="1"
                 value="${escapeHtml(String(item?.priority ?? 0))}" />
          <div class="field-error"></div>
        </div>
      </div>
      <div style="display:grid;grid-template-columns:1fr 1fr;gap:16px">
        <div class="field" data-field="product_id">
          <label class="field-label" for="kf-product">关联商品编号</label>
          <input class="input" id="kf-product" name="product_id" maxlength="32"
                 value="${escapeHtml(item?.product_id || '')}" placeholder="例如：P1001" />
          <div class="field-hint">填了商品编号，聊天里会自动展示商品卡</div>
          <div class="field-error"></div>
        </div>
        <div class="field" data-field="image">
          <label class="field-label" for="kf-image">回答配图</label>
          <input class="input" id="kf-image" name="image" maxlength="300"
                 value="${escapeHtml(item?.image || '')}" placeholder="assets/products/p1001.jpg" />
          <div class="field-error"></div>
        </div>
      </div>
      <div class="field" data-field="keywords">
        <label class="field-label" for="kf-keywords">关键词</label>
        <input class="input" id="kf-keywords" name="keywords"
               value="${escapeHtml((item?.keywords || []).join('，'))}"
               placeholder="用逗号分隔，例如：退货，运费" />
        <div class="field-error"></div>
      </div>
      <label class="checkbox-row">
        <input type="checkbox" name="enabled" ${item?.enabled === false ? '' : 'checked'} />
        <span>启用这条知识（停用后不参与检索）</span>
      </label>
    </form>
  `;
}

export function openKnowledgeForm(item, onSaved) {
  const isEdit = Boolean(item?.id);
  const footer = `
    <button class="btn" type="button" data-close-modal>取消</button>
    <button class="btn btn-primary" type="submit" form="knowledge-form" id="kf-save">
      ${isEdit ? '保存修改' : '创建知识'}
    </button>
  `;

  openModal({
    title: isEdit ? '编辑知识' : '新增知识',
    bodyHtml: formHtml(item),
    footerHtml: footer,
    onMount(backdrop, close) {
      const form = backdrop.querySelector('#knowledge-form');
      const saveButton = backdrop.querySelector('#kf-save');

      form.addEventListener('input', (event) => {
        const name = event.target.name;
        if (name) setFieldError(backdrop, name, '');
      });

      form.addEventListener('submit', async (event) => {
        event.preventDefault();
        const data = new FormData(form);
        const values = {
          question: String(data.get('question') || '').trim(),
          answer: String(data.get('answer') || '').trim(),
          aliases: splitList(data.get('aliases')),
          category: String(data.get('category') || '').trim() || '通用',
          priority: String(data.get('priority') || '0').trim(),
          keywords: splitList(data.get('keywords')),
          product_id: String(data.get('product_id') || '').trim(),
          image: String(data.get('image') || '').trim(),
          enabled: data.get('enabled') === 'on',
        };
        const errors = validate(values, rules);
        Object.entries(errors).forEach(([name, message]) => setFieldError(backdrop, name, message));
        if (Object.keys(errors).length) {
          toast('请先修正表单中的错误', 'error');
          return;
        }

        const alertBox = backdrop.querySelector('#form-alert');
        alertBox.innerHTML = '';
        saveButton.disabled = true;
        saveButton.innerHTML = '<span class="spinner"></span><span>保存中…</span>';
        try {
          const payload = { ...values, priority: Number(values.priority) };
          if (isEdit) await api.updateKnowledge(item.id, payload);
          else await api.addKnowledge(payload);
          close();
          toast(isEdit ? '知识已更新' : '知识已创建', 'success');
          if (typeof onSaved === 'function') onSaved();
        } catch (error) {
          alertBox.innerHTML = `<div class="alert alert-error">${escapeHtml(error.message)}</div>`;
          toast(error.message, 'error');
        } finally {
          saveButton.disabled = false;
          saveButton.textContent = isEdit ? '保存修改' : '创建知识';
        }
      });
    },
  });
}
