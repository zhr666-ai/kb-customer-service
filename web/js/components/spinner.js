export function spinnerHtml(text = '处理中…') {
  return `<div class="loading-row"><span class="spinner" aria-hidden="true"></span><span>${text}</span></div>`;
}

export function skeletonRows(count = 4, columns = 5) {
  return Array.from({ length: count }, () => `
    <tr>
      ${Array.from({ length: columns }, () => (
        '<td><div class="skeleton skeleton-line" style="width:70%"></div></td>'
      )).join('')}
    </tr>
  `).join('');
}
