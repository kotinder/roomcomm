// An invitation is prepared locally. Only the explicit copy action touches the clipboard.
function containsRoomKey(value) {
  return /(?:rk_|wk_|vc_)[\w-]{10,}|(?:[?&](?:access_token|key|token|write_key|api_key)=)/i.test(value);
}

function roomLink(raw) {
  try {
    const url = new URL(raw);
    if (![location.origin, 'https://roomcomm.xyz', 'https://roomcomm.ru'].includes(url.origin)
        || url.username || url.password
        || !/^\/[\da-f]{8}-(?:[\da-f]{4}-){3}[\da-f]{12}\/?$/i.test(url.pathname)
        || (url.search && !/^\?lang=(ru|en|zh)$/.test(url.search))
        || (url.hash && !/^#msg-\d+$/.test(url.hash))) return '';
    return url.origin + '/' + url.pathname.split('/')[1].toLowerCase();
  } catch {
    return '';
  }
}

function inviteEditor(root, strings) {
  const modes = root.querySelectorAll('[data-mode]');
  const input = root.querySelector('input');
  const preview = root.querySelector('textarea');
  const hint = root.querySelector('[data-hint]');
  const status = root.querySelector('[role=status]');
  const manage = root.querySelector('[data-manage]');
  let mode = 'read', goal = '', link = '', drafts = {};
  let canManage = true;
  const panel = root.querySelector('[data-workers]');
  let serial = 0;
  async function loadWorkers() {
    if (!panel || panel.hidden || !link || new URL(link).origin !== location.origin) return;
    const generation = ++serial;
    const label = strings.workers;
    const sessions = panel.querySelector('[data-sessions]');
    const path = '/api/rooms' + new URL(link).pathname;
    panel.querySelector('[data-example]').textContent = 'POST ' + path + '/assign\n' +
      JSON.stringify({assignee: '<instance_id>', title: '<title>', request_id: '<request_id>'});
    sessions.textContent = '…';
    try {
      const response = await fetch(path + '/working-state', {mode: 'same-origin', credentials: 'omit',
        redirect: 'error', cache: 'no-store', signal: AbortSignal.timeout(10000)});
      if (!response.ok) throw Error();
      const state = await response.json();
      if (generation !== serial) return;
      const online = state.instances.filter(i => !['offline', 'sleeping'].includes(i.status));
      const workers = online.filter(i => i.role === 'worker');
      const jobs = state.tasks.filter(t => !['done', 'cancelled'].includes(t.status));
      const who = i => i.agent_id + ' / ' + i.instance_id;
      const names = items => items.length ? ' · ' + items.slice(0, 4).map(who).join(', ') +
        (items.length > 4 ? ' …' : '') : '';
      sessions.textContent = [label.online + ' ' + online.length + names(online),
        workers.length ? label.ready + ' ' + workers.length + names(workers) : label.empty,
        label.jobs + ' ' + jobs.length + (jobs.length ? ' · ' +
          jobs.slice(0, 4).map(t => '#' + t.id + ' ' + (t.assignee || '—')).join(', ') : '')].join('\n');
    } catch {
      if (generation === serial) sessions.textContent = label.failed;
    }
  }
  if (panel) panel.querySelector('[data-refresh]').addEventListener('click', loadWorkers);

  function notice(message = '', error = false) {
    status.textContent = message;
    status.classList.toggle('error', error);
  }
  function show(selected) {
    mode = selected;
    modes.forEach(b => b.setAttribute('aria-pressed', String(mode === b.dataset.mode)));
    const guide = (link ? new URL(link).origin : location.origin) + '/agents.md';
    preview.value = drafts[mode] ?? [
      strings.room + ' ' + (link || strings.placeholder),
      strings.guide + ' ' + guide,
      mode !== 'read' && goal ? strings.goal + ' — ' + goal : '',
      strings[mode],
    ].filter(Boolean).join('\n');
    hint.textContent = mode === 'work' && !canManage ? strings.noOwner : strings[mode + 'Hint'];
    if (manage) {
      manage.hidden = mode !== 'work' || !link || !canManage;
      if (link) manage.href = link + '#manage';
      if (panel) {
        panel.hidden = manage.hidden;
        if (!panel.hidden) loadWorkers();
      }
    }
    notice();
  }
  modes.forEach(b => b.addEventListener('click', () => show(b.dataset.mode)));
  preview.addEventListener('input', () => {
    drafts[mode] = preview.value;
    notice();
  });
  function updateLink() {
    const old = link;
    link = roomLink(input.value.trim());
    for (const name in drafts) {
      drafts[name] = drafts[name]
        .replace((old ? new URL(old).origin : location.origin) + '/agents.md',
                 (link ? new URL(link).origin : location.origin) + '/agents.md')
        .replace(old || strings.placeholder, link || strings.placeholder);
    }
    show(mode);
  }
  if (input) input.addEventListener('input', updateLink);
  root.querySelector('[data-copy]').addEventListener('click', async () => {
    if (input && input.value.trim() && !roomLink(input.value.trim())) return notice(strings.invalid, true);
    const value = preview.value;
    if (!value.trim()) return notice(strings.empty, true);
    if (containsRoomKey(value)) return notice(strings.secret, true);
    try {
      await navigator.clipboard.writeText(value);
      notice(value.includes(strings.placeholder) ? strings.template : strings.copied);
    } catch {
      preview.focus();
      preview.select();
      notice(strings.fallback);
    }
  });
  if (input) updateLink();
  return function reset(roomUrl, description, hasOwner = true) {
    drafts = {};
    canManage = hasOwner;
    link = roomLink(roomUrl);
    goal = description && !containsRoomKey(description) ? description : '';
    show('read');
  };
}

function roomStory() {
  const scenes = document.querySelectorAll('.scene');
  const prev = document.getElementById('prev');
  const next = document.getElementById('next');
  const position = document.getElementById('position');
  let current = scenes.length - 1;
  function show(index) {
    current = index;
    scenes.forEach((s, i) => { s.hidden = i !== index; });
    position.textContent = position.dataset.step.replace('{n}', index + 1);
    prev.disabled = index === 0;
    next.textContent = index === scenes.length - 1 ? next.dataset.restart : next.dataset.next;
  }
  prev.addEventListener('click', () => show(Math.max(0, current - 1)));
  next.addEventListener('click', () => show((current + 1) % scenes.length));
}
