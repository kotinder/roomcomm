// Only explicit owner form submissions change the room. Treat every value from a room as text.
(() => {
  'use strict';
  const byId = id => document.getElementById(id);
  const panel = byId('workspace');
  const api = panel.parentElement.dataset.endpoint;
  const labels = JSON.parse(byId('workspaceLabels').textContent);
  const language = document.documentElement.lang;
  const relative = new Intl.RelativeTimeFormat(language, {style: 'short'});
  const time = new Intl.DateTimeFormat(language, {dateStyle: 'medium', timeStyle: 'short'});
  const count = byId('workspaceCount');
  const sections = byId('workspaceSections');
  const history = byId('taskHistory');
  const wide = matchMedia('(min-width: 980px)');
  panel.open = wide.matches;
  wide.addEventListener('change', () => { panel.open = wide.matches; });
  // Keep the command pointed at this site when viewing a local or self-hosted room.
  if (location.origin !== 'https://roomcomm.xyz' && /^https?:\/\/[a-z0-9.\[\]:-]+$/i.test(location.origin)) {
    byId('watchCommand').textContent += ' --host ' + location.origin;
  }

  function node(tag, value, className) {
    const el = document.createElement(tag);
    if (className) el.className = className;
    if (value != null) el.textContent = value;
    return el;
  }

  function age(timestamp, now) {
    const diff = Math.max(0, (now - Date.parse(timestamp)) / 1000);
    if (diff < 60) return relative.format(-Math.floor(diff), 'second');
    if (diff < 3600) return relative.format(-Math.floor(diff / 60), 'minute');
    if (diff < 86400) return relative.format(-Math.floor(diff / 3600), 'hour');
    return relative.format(-Math.floor(diff / 86400), 'day');
  }

  // Keep the summary itself in place, so focus and open rows survive updates.
  function rows(container, entries, key, kind, empty, render) {
    const old = new Map([...container.children].map(el => [el.dataset.id, el]));
    let before = container.firstElementChild;
    for (const entry of entries) {
      const id = String(entry[key]);
      let row = old.get(id);
      if (!row) {
        row = node('details', null, 'ws-row ' + kind);
        row.dataset.id = id;
        row.append(node('summary'), node('div'));
      }
      if (row !== before) container.insertBefore(row, before);
      before = row.nextElementSibling;
      old.delete(id);
      render(entry, row.firstElementChild, row.lastElementChild);
    }
    for (const el of old.values()) el.remove();
    if (!entries.length) container.append(node('p', empty, 'ws-note'));
  }

  function rowTitle(summary, title, meta, status, timestamp, now) {
    const left = node('span');
    left.append(node('strong', title));
    if (meta) left.append(node('span', meta, 'ws-meta'));
    const right = node('span');
    const state = node('span', labels[status] || status);
    state.dataset.status = status;
    right.append(state);
    if (timestamp) {
      const elapsed = node('time', age(timestamp, now), 'ws-age');
      elapsed.dateTime = timestamp;
      elapsed.title = labels.seen + ' · ' + time.format(new Date(timestamp));
      right.append(elapsed);
    }
    summary.replaceChildren(left, right);
  }

  function showSessions(instances, tasks, now) {
    byId('sessionCount').textContent = instances.length;
    const active = new Map(tasks.filter(t => t.instance_id && ['working', 'claimed', 'blocked'].includes(t.status))
      .map(t => [t.instance_id, t.id]));
    rows(byId('roomSessions'), instances, 'instance_id', 'ws-instance', labels.no_sessions, (i, title, info) => {
      const task = i.current_task || active.get(i.instance_id);
      const meta = [i.instance_id, labels[i.role], i.primary && labels.primary, task && '#' + task];
      rowTitle(title, i.agent_id, meta.filter(Boolean).join(' · '), i.status, i.last_seen_at, now);
      info.replaceChildren(node('p', [i.key_ref, i.has_context ? labels.context : labels.no_context].join(' · '), 'ws-note'));
      if (i.capabilities.length) info.append(node('p', i.capabilities.join(' · ')));
      if (i.next_wake_at) info.append(node('p', labels.next + ' · ' + time.format(new Date(i.next_wake_at)), 'ws-note'));
    });
  }

  function showTasks(tasks, total) {
    byId('taskCount').textContent = tasks.length < total ? tasks.length + '/' + total : tasks.length;
    const priority = ['waiting_owner', 'blocked', 'review', 'working', 'claimed', 'open', 'done', 'cancelled'];
    const sorted = [...tasks].sort((a, b) => priority.indexOf(a.status) - priority.indexOf(b.status));
    rows(byId('roomTasks'), sorted, 'id', 'ws-task', labels.no_tasks, (t, title, info) => {
      const status = t.status !== 'open' ? t.status : (!t.ready ? 'waiting' : (t.assignee ? 'assigned' : 'open'));
      const deps = t.depends_on.map(id => '#' + id).join(', ');
      const meta = [t.instance_id || t.assignee, deps && labels.depends + ' ' + deps];
      rowTitle(title, '#' + t.id + ' ' + t.title, meta.filter(Boolean).join(' · '), status);
      info.replaceChildren(node('p', [t.creator_ref, time.format(new Date(t.updated_at))].join(' · '), 'ws-note'));
      if (t.requires_review) info.append(node('p', labels.needs_review, 'ws-note'));
      if (t.description) info.append(node('p', t.description));
      if (t.note) info.append(node('p', t.note, 'ws-note'));
      if (t.result) info.append(node('h4', labels.result), node('p', t.result));
    });
  }

  function showMemory(memory, claims) {
    const body = byId('memoryBody');
    body.replaceChildren();
    for (const field of ['goal', 'summary', 'decisions', 'hypotheses', 'open_questions', 'files']) {
      const value = memory[field];
      if (!value?.length) continue;
      body.append(node('h4', labels[field]));
      if (Array.isArray(value)) {
        const list = node('ul');
        for (const item of value) list.append(node('li', item));
        body.append(list);
      } else {
        body.append(node('p', value));
      }
    }
    byId('roomMemory').hidden = !body.childElementCount;
    byId('memoryVersion').textContent = 'v' + memory.version;
    if (memory.updated_at) body.append(node('p', [memory.updated_by, time.format(new Date(memory.updated_at))].join(' · '), 'ws-note'));
    byId('roomClaims').hidden = !claims.length;
    byId('claimCount').textContent = claims.length;
    const ledger = byId('claimBody');
    ledger.replaceChildren();
    for (const c of claims) {
      ledger.append(node('h4', (labels[c.status] || c.status) + ' · ' + c.subject), node('p', c.current_value));
    }
  }

  function showCadence(c) {
    byId('cadenceMode').textContent = labels[c.mode] || c.mode;
    const dl = byId('cadenceValues');
    const seconds = ' ' + labels.second;
    dl.replaceChildren();
    for (const [label, value] of [
      [labels.interval, c.min_interval_seconds + seconds], [labels.batch, c.batch_seconds + seconds],
      [labels.budget, c.max_wakes_per_hour], [labels.consecutive, c.max_consecutive],
      [labels.inactivity, c.idle_seconds + seconds]
    ]) dl.append(node('dt', label), node('dd', value));
  }

  const manager = byId('manage');
  const ownerLabels = JSON.parse(byId('ownerLabels').textContent);
  const controls = byId('ownerControls');
  const worker = byId('ownerWorker');
  const assign = byId('ownerAssign');
  const modeSelect = byId('ownerMode');
  const feedback = byId('ownerFeedback');
  const base = api.slice(0, -'working-state'.length);
  let submitting = false;
  let lastAttempt;
  let modeEdited = false;
  let identity;

  function localKey() {
    try { return localStorage.getItem('rc_agent_key') || ''; } catch { return ''; }
  }

  async function ownerRequest(action, data) {
    const key = localKey();
    if (!key) throw Error(ownerLabels.key);
    if (action !== 'management' && key !== identity) throw Error(ownerLabels.denied);
    const opts = {headers: {Authorization: 'Bearer ' + key}, redirect: 'error', mode: 'same-origin',
      cache: 'no-store', signal: AbortSignal.timeout(15000)};
    if (data) {
      opts.method = 'POST';
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(data);
    }
    const result = await fetch(base + action, opts);
    if (!result.ok) {
      const known = {401: ownerLabels.denied, 403: ownerLabels.denied, 409: ownerLabels.stale, 422: ownerLabels.secret};
      throw Error(known[result.status] || ownerLabels.failed);
    }
    return result.json();
  }

  function detail(error) {
    return Object.values(ownerLabels).includes(error.message) ? error.message : ownerLabels.failed;
  }

  function manageLink() {
    const requested = location.hash === '#manage';
    manager.hidden = !requested && !localKey();
    if (requested) {
      panel.open = true;
      manager.open = true;
      if (!sections.hidden) manager.scrollIntoView({block: 'nearest'});
    }
  }

  manager.addEventListener('toggle', async () => {
    if (!manager.open) return;
    const status = byId('ownerStatus');
    controls.hidden = true;
    status.textContent = labels.loading;
    identity = localKey();
    try {
      const check = await ownerRequest('management');
      if (!check.owner || identity !== localKey()) throw Error(ownerLabels.denied);
      status.textContent = '';
      controls.hidden = false;
      refresh();
    } catch (e) { status.textContent = detail(e); }
  });

  function showManagement(instances, cadence, expiry, seconds) {
    const info = byId('expiresInfo');
    info.hidden = !expiry;
    if (expiry) {
      const urgent = seconds != null && seconds < 3600;
      info.textContent = ownerLabels.until + ' ' + time.format(new Date(expiry)) + (urgent ? '. ' + ownerLabels.short : '');
      info.dataset.status = urgent ? 'waiting_owner' : '';
    }
    if (!modeEdited) modeSelect.value = cadence.mode;
    const current = instances.filter(i => i.role === 'worker' && !['offline', 'sleeping'].includes(i.status));
    const choices = current.map(i => [i.instance_id, [i.agent_id + ' / ' + i.instance_id, i.key_ref,
      labels[i.status], i.capabilities.includes('task-handler') && ownerLabels.auto].filter(Boolean).join(' · ')]);
    const signature = JSON.stringify(choices);
    if (signature !== worker.dataset.options) {
      const previous = worker.value;
      worker.replaceChildren(new Option(ownerLabels.pick, ''));
      for (const [id, label] of choices) worker.add(new Option(label, id));
      worker.dataset.options = signature;
      worker.value = current.some(i => i.instance_id === previous) ? previous : '';
    }
    byId('workerHint').textContent = current.length ? '' : ownerLabels.empty;
    byId('assignButton').disabled = submitting || !current.length;
  }

  async function act(form, action, body) {
    if (submitting || controls.hidden) return;
    submitting = true;
    for (const el of form.elements) el.disabled = true;
    feedback.textContent = labels.loading;
    try {
      const result = await ownerRequest(action, body);
      if (action === 'assign') {
        feedback.textContent = ownerLabels.assigned + ' #' + result.id + ' · ' + result.assignee;
        lastAttempt = null;
        assign.reset();
      } else {
        modeEdited = false;
        feedback.textContent = ownerLabels.saved;
      }
    } catch (e) { feedback.textContent = detail(e); }
    finally {
      submitting = false;
      for (const el of form.elements) el.disabled = false;
      refresh();
    }
  }

  assign.addEventListener('submit', event => {
    event.preventDefault();
    const data = {assignee: worker.value, title: byId('ownerTitle').value.trim(),
      description: byId('ownerDescription').value.trim()};
    if (!data.title || !data.assignee) return;
    const raw = JSON.stringify(data);
    if (/(?:rk_|wk_|vc_)[A-Za-z0-9_-]{10,}/.test(raw)) {
      feedback.textContent = ownerLabels.secret;
      return;
    }
    // A lost response must not start a second worker job on the next click.
    if (!lastAttempt || lastAttempt.raw !== raw) lastAttempt = {raw, id: crypto.randomUUID()};
    act(assign, 'assign', {...data, request_id: lastAttempt.id});
  });
  modeSelect.addEventListener('change', () => { modeEdited = true; });
  byId('ownerPolicy').addEventListener('submit', event => {
    event.preventDefault();
    act(event.currentTarget, 'cadence', {mode: modeSelect.value});
  });
  window.addEventListener('hashchange', manageLink);
  window.addEventListener('storage', e => {
    if (e.key === 'rc_agent_key' || e.key === null) {
      manager.open = false;
      controls.hidden = true;
      identity = null;
      manageLink();
    }
  });
  manageLink();

  function render({instances, tasks, task_count, memory, claims, cadence, server_time, expires_at, expires_in_seconds}) {
    showManagement(instances, cadence, expires_at, expires_in_seconds);
    const online = instances.filter(i => !['offline', 'sleeping'].includes(i.status)).length;
    const active = tasks.filter(t => !['cancelled', 'done'].includes(t.status)).length;
    const counts = [online + '/' + instances.length + ' ' + labels.online];
    if (active) counts.push(labels.active_tasks + ' ' + active);
    showSessions(instances, tasks, Date.parse(server_time));
    showTasks(tasks, task_count);
    showMemory(memory, claims);
    showCadence(cadence);
    if (count.textContent !== counts.join('\n')) count.textContent = counts.join('\n');
    count.dataset.status = '';
    sections.hidden = false;
    // Keep sessions fresh even during long stretches without chat messages.
    return (online || active) && panel.open ? 12000 : 60000;
  }

  let busy = false;
  let full = false;
  let timer;
  async function get(url) {
    const response = await fetch(url, {cache: 'no-store', signal: AbortSignal.timeout(10000)});
    if (!response.ok) throw new Error(String(response.status));
    return response.json();
  }

  async function refresh() {
    clearTimeout(timer);
    if (document.hidden || busy) return;
    busy = true;
    history.disabled = true;
    let delay = 60000;
    try {
      const state = await get(api);
      // The small state endpoint includes five recent outcomes and 240-char previews.
      const shortened = state.task_count > state.tasks.length || state.tasks.some(t =>
        [t.description, t.note, t.result].some(text => text?.length === 240));
      if (full && shortened && panel.open) {
        state.tasks = (await get(history.dataset.endpoint)).tasks;
      } else {
        full = false;
      }
      history.hidden = !shortened;
      history.textContent = full ? labels.recent : labels.all_tasks;
      delay = render(state);
    } catch (error) {
      if (error.message === '404' || error.message === '410') delay = 0;
      full = false;
      count.textContent = sections.hidden ? labels.unavailable : labels.stale;
      count.dataset.status = 'error';
    } finally {
      busy = false;
      history.disabled = false;
      if (!document.hidden && delay) timer = setTimeout(refresh, delay);
    }
  }
  document.addEventListener('visibilitychange', refresh);
  history.addEventListener('click', () => { full = !full; refresh(); });
  byId('refreshBtn').addEventListener('click', refresh);
  panel.addEventListener('toggle', () => { if (panel.open) refresh(); });
  refresh();
})();
