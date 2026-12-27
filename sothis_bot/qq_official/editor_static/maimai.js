'use strict';

function createMaiPanel(byId, element, request) {
  const panel = byId('mai-panel'), list = byId('mai-list'), form = byId('mai-add');
  const error = byId('mai-error'), refresh = byId('mai-refresh'), loading = byId('mai-loading');
  const links = [...byId('mai-nav').querySelectorAll('a')];
  const groups = byId('mai-groups'), persona = byId('mai-persona'), memory = byId('mai-memory');
  const profiles = byId('mai-profile'), newName = byId('mai-profile-name'), savePersona = byId('mai-save-persona');
  const fields = {
    nickname: byId('mai-nickname'),
    personality: byId('mai-personality'),
    behavior_style: byId('mai-behavior'),
    reply_style: byId('mai-expression')
  };
  const group = byId('mai-group'), member = byId('mai-member'), manual = byId('mai-manual');
  const memoryForm = byId('mai-memory-form'), empty = byId('mai-memory-empty'), mode = byId('mai-memory-mode');
  const descriptions = {
    waiting: '等待聊天服务就绪',
    ready: '聊天服务已就绪',
    unconfigured: '等待配置模型服务',
    expired: '聊天额度待确认',
    unavailable: '聊天服务暂不可用',
    offline: '聊天服务离线'
  };
  let sequence = 0, saving = false, settings, profile, currentGroup, currentMember, detail;

  function page() { return links.find(link => link.hash === location.hash); }
  function dirty() {
    if (profile) {
      return !newName.disabled || Object.entries(fields).some(([key, input]) => input.value !== profile[key]);
    }
    return !!detail && manual.value !== detail.manual;
  }
  function canLeave() {
    return !saving && (!dirty() || window.confirm('还有修改没有保存，放弃这次修改？'));
  }

  // 页面切换和退出登录后，迟到的响应不能再填回页面。
  async function run(path, body, render) {
    const ticket = ++sequence;
    error.hidden = true;
    saving = body !== undefined;
    refresh.disabled = true;
    for (const container of [groups, persona, memory]) container.inert = true;
    loading.textContent = saving ? '正在保存…' : '正在载入…';
    loading.hidden = false;
    try {
      const result = await request(path, body);
      if (ticket === sequence) return render(result);
    } catch (cause) {
      if (ticket !== sequence) return;
      error.textContent = cause.message;
      error.hidden = false;
      error.scrollIntoView({block:'nearest'});
    } finally {
      if (ticket === sequence) {
        saving = false;
        loading.hidden = true;
        refresh.disabled = false;
        for (const container of [groups, persona, memory]) container.inert = false;
      }
    }
  }

  function options(select, items, preferred) {
    select.replaceChildren(...items.map(([value, name]) => {
      const option = element('option', name);
      option.value = value;
      option.selected = value === preferred;
      return option;
    }));
    select.disabled = !items.length;
  }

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

  function update(body) {
    return run('maimai', body, ({groups}) => {
      if (body?.operation === 'add') form.reset();
      list.replaceChildren(...groups.map(row));
      if (!groups.length) list.append(element('p', '暂未添加测试群', 'muted'));
    });
  }

  form.onsubmit = event => {
    event.preventDefault();
    update({operation:'add', code:byId('mai-code').value.trim(), label:byId('mai-label').value.trim()});
  };
  function personaState() {
    const active = profile.name === settings.selected;
    byId('mai-persona-state').textContent = dirty() ? '未保存' : '';
    savePersona.disabled = active && !dirty();
    savePersona.textContent = !newName.disabled ? '另存并启用' :
      active ? '保存修改' : dirty() ? '保存并启用' : '启用此方案';
  }

  function copying(create) {
    byId('mai-new-profile').hidden = newName.disabled = !create;
    byId('mai-copy').textContent = create ? '取消另存' : '另存为新方案';
    newName.value = '';
    newName.setCustomValidity('');
    if (create) newName.focus();
    personaState();
  }

  function selectProfile() {
    error.hidden = true;
    profile = {...settings.profiles[profiles.selectedIndex], nickname:settings.nickname};
    for (const [key, input] of Object.entries(fields)) {
      input.value = profile[key];
      input.setCustomValidity('');
    }
    copying(false);
  }

  function renderPersona(result) {
    settings = result;
    const choices = settings.profiles.map(item =>
      [item.name, item.name + (item.name === settings.selected ? ' · 使用中' : '')]);
    options(profiles, choices, settings.selected);
    selectProfile();
    persona.hidden = false;
  }

  profiles.onchange = () => {
    if (!canLeave()) { profiles.value = profile.name; return; }
    selectProfile();
  };
  byId('mai-copy').onclick = () => copying(newName.disabled);
  persona.oninput = event => {
    event.target.setCustomValidity('');
    personaState();
  };
  persona.onsubmit = event => {
    event.preventDefault();
    const create = !newName.disabled;
    const name = create ? newName.value.trim() : profile.name;
    if (create && (!name || settings.profiles.some(item => item.name === name))) {
      newName.setCustomValidity(name ? '已经有同名的人设方案' : '请填写新方案名称');
      newName.reportValidity();
      return;
    }
    const body = {revision:settings.revision, name, create};
    for (const [key, input] of Object.entries(fields)) {
      body[key] = input.value.trim();
      if (input.required && !body[key]) {
        input.setCustomValidity('请填写内容');
        input.reportValidity();
        return;
      }
    }
    run('maimai/persona', body, renderPersona);
  };

  function memoryState() {
    byId('mai-memory-state').textContent = dirty() ? '未保存' : '';
    byId('mai-save-memory').disabled = !dirty() || !manual.value.trim();
  }

  function showDetail(result) {
    detail = result;
    mode.textContent = detail.manual ? '手动记忆优先' : '使用自动印象';
    byId('mai-auto').hidden = !detail.manual;
    byId('mai-automatic').textContent = detail.automatic || '还没有形成自动印象。';
    manual.value = detail.manual;
    memoryState();
    memoryForm.hidden = mode.hidden = false;
  }

  function clearDetail() {
    detail = undefined;
    memoryForm.hidden = mode.hidden = empty.hidden = true;
    byId('mai-automatic').textContent = '';
    manual.value = '';
  }

  function selectMember() {
    clearDetail();
    currentMember = Number(member.value);
    return run('maimai/memory?group=' + currentGroup + '&member=' + currentMember, undefined, showDetail);
  }

  function selectGroup(preferredMember) {
    clearDetail();
    options(member, []);
    currentGroup = Number(group.value);
    if (!currentGroup) {
      empty.textContent = '还没有添加测试群。';
      empty.hidden = false;
      return;
    }
    return run('maimai/memory?group=' + currentGroup, undefined, ({members}) => {
      options(member, members.map(item => [item.id, item.name]), preferredMember);
      if (members.length) return selectMember();
      empty.textContent = '这个群还没有群友记录。';
      empty.hidden = false;
    });
  }

  function loadMemory() {
    return run('maimai', undefined, ({groups}) => {
      options(group, groups.map(item => [item.id,
        (item.label || '测试群 ' + item.id) + (item.enabled ? '' : ' · 已暂停')]), currentGroup);
      memory.hidden = false;
      return selectGroup(Number(group.value) === currentGroup ? currentMember : undefined);
    });
  }

  group.onchange = () => {
    if (!canLeave()) { group.value = currentGroup; return; }
    selectGroup();
  };
  member.onchange = () => {
    if (!canLeave()) { member.value = currentMember; return; }
    selectMember();
  };
  function saveMemory(text) {
    run('maimai/memory', {group:currentGroup, member:currentMember, revision:detail.revision, manual:text}, showDetail);
  }
  manual.oninput = memoryState;
  memoryForm.onsubmit = event => {
    event.preventDefault();
    const text = manual.value.trim();
    if (text) saveMemory(text);
  };
  byId('mai-auto').onclick = () => {
    if (detail.manual && window.confirm('清除「' + detail.name + '」的手动记忆，恢复自动印象？')) saveMemory('');
  };

  function hide() {
    sequence++;
    panel.hidden = groups.hidden = persona.hidden = memory.hidden = true;
    error.hidden = loading.hidden = true;
    error.textContent = '';
    saving = false;
    settings = profile = currentGroup = currentMember = undefined;
    form.reset();
    list.replaceChildren();
    persona.reset();
    clearDetail();
    for (const select of [profiles, group, member]) select.replaceChildren();
  }

  function reload() {
    if (location.hash === '#maimai-persona') return run('maimai/persona', undefined, renderPersona);
    if (location.hash === '#maimai-memory') return loadMemory();
    groups.hidden = false;
    return update();
  }
  refresh.onclick = () => { if (canLeave()) reload(); };
  function show() {
    hide();
    for (const link of links) {
      if (link === page()) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    }
    refresh.textContent = location.hash === '#maimai' ? '刷新状态' : '重新载入';
    panel.hidden = false;
    return reload();
  }
  return {show, hide, dirty, canLeave, page};
}
