'use strict';

function createMaiPanel(byId, element, request) {
  const panel = byId('mai-panel'), list = byId('mai-list'), form = byId('mai-add');
  const error = byId('mai-error');
  const descriptions = {
    waiting: '等待聊天服务就绪',
    ready: '聊天服务已就绪',
    unconfigured: '等待配置模型服务',
    expired: '聊天额度待确认',
    unavailable: '聊天服务暂不可用',
    offline: '聊天服务离线'
  };
  let sequence = 0;

  function button(text, onClick) {
    const node = element('button', text);
    node.type = 'button';
    node.onclick = onClick;
    return node;
  }

  function row(item) {
    const container = element('div', undefined, 'mai-group');
    const summary = element('div', undefined, 'mai-summary');
    const name = item.label || '测试群 ' + item.id;
    summary.append(element('strong', name), element('span', item.enabled ? '已启用' : '已暂停',
      item.enabled ? 'tag' : 'tag deferred'));
    if (item.enabled) {
      summary.append(element('span', descriptions[item.status] || descriptions.waiting, 'small muted'));
    }
    const actions = element('div', undefined, 'mai-buttons');
    const change = (operation, label) => update({operation, id:item.id, revision:item.revision, label});
    const edit = element('form', undefined, 'mai-edit');
    const input = element('input');
    input.value = item.label;
    input.maxLength = 32;
    input.placeholder = '测试群 ' + item.id;
    input.setAttribute('aria-label', '群备注');
    edit.hidden = true;
    edit.onsubmit = event => {
      event.preventDefault();
      change('rename', input.value.trim());
    };
    edit.append(input, element('button', '保存备注', 'primary'), button('取消', () => { edit.hidden = true; }));
    actions.append(
      button(item.enabled ? '暂停' : '恢复', () => change(item.enabled ? 'pause' : 'resume')),
      button('改备注', () => { edit.hidden = false; input.value = item.label; input.focus(); }),
      button('移除', () => {
        if (window.confirm('移除「' + name + '」后将停止接收这个群的聊天。重新添加需要新群码。')) change('remove');
      })
    );
    container.append(summary, actions, edit);
    return container;
  }

  async function update(body) {
    const ticket = ++sequence;
    error.hidden = true;
    panel.inert = true;
    try {
      const {groups} = await request('maimai', body);
      if (ticket !== sequence) return;
      if (body?.operation === 'add') form.reset();
      list.replaceChildren(...groups.map(row));
      if (!groups.length) list.append(element('p', '暂未添加测试群', 'muted'));
    } catch (cause) {
      if (ticket !== sequence) return;
      error.textContent = cause.message;
      error.hidden = false;
    } finally {
      if (ticket === sequence) panel.inert = false;
    }
  }

  form.onsubmit = event => {
    event.preventDefault();
    update({operation:'add', code:byId('mai-code').value.trim(), label:byId('mai-label').value.trim()});
  };
  byId('mai-refresh').onclick = () => update();
  return {
    show() {
      panel.hidden = false;
      return update();
    },
    hide() {
      sequence++;
      panel.hidden = true;
      panel.inert = false;
      form.reset();
      list.replaceChildren();
    }
  };
}
