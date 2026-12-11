/* Mounted only in the Players & Items panel. Refreshes on the existing round observations. */
window.HUB_COOPERATION = (api, isRevealed, checkView, disclose, analysisReasons) => {
  const panel = document.getElementById('round-cooperation');
  if (!panel) return null;
  const {t, locale} = window.HUB_I18N;
  const writable = panel.dataset.writable === '1';
  const own = new Set(JSON.parse(panel.dataset.ownSlots));
  const checks = panel.querySelector('#round-check-bookmarks');
  const group = panel.querySelector('#round-group-progression');
  const tasks = panel.querySelector('#round-tasks');
  const checkSlot = checks?.querySelector('[data-bookmark-slot]');
  const checkList = checks?.querySelector('[data-bookmark-list]');
  const checkMessage = checks?.querySelector('[data-bookmark-summary]');
  const checkFilter = checks?.querySelector('[data-bookmark-filter]');
  const checkSearch = checks?.querySelector('[data-bookmark-query]');
  const checkMore = checks?.querySelector('[data-bookmark-more]');
  const bookmarkView = checkList && checkView(checkList, 'round-cooperation-list');
  const taskList = tasks.querySelector('[data-task-list]');
  const taskMessage = tasks.querySelector('[data-task-summary]');
  const taskCount = tasks.querySelector('[data-task-count]');
  const taskCreate = tasks.querySelector('[data-task-create]');
  const taskPrev = tasks.querySelector('[data-task-prev]');
  const taskNext = tasks.querySelector('[data-task-next]');
  const groupFilter = group?.querySelector('[data-group-filter]');
  const groupRefresh = group?.querySelector('[data-group-refresh]');
  const groupList = group?.querySelector('[data-group-list]');
  const groupMessage = group?.querySelector('[data-group-message]');
  const groupSlots = group?.querySelector('[data-group-slots]');
  const groupPrev = group?.querySelector('[data-group-prev]');
  const groupNext = group?.querySelector('[data-group-next]');
  const markers = new Map(), markerLoads = new Map();
  const marks = {
    later: t('Später überprüfen'), blocked: t('Momentan praktisch nicht erreichbar'),
    tried: t('Bereits versucht'), help: t('Benötige Unterstützung'),
  };
  const kinds = {
    item: t('Item-Anfrage'), hint: t('Gemeinsamer Hinweis'), check: t('Unterstützung bei einem Check'), free: t('Freie Aufgabe'),
  };
  const states = {open: t('Offen'), working: t('In Bearbeitung'), done: t('Erledigt')};
  const visible = section => section?.open && !panel.closest('[data-round-panel]').hidden && !document.hidden;
  const query = value => value.trim().toLocaleLowerCase(locale);
  let epoch = 0, checksSequence = 0, tasksSequence = 0, taskPage = 1, checkLimit = 40, checkData, lastEvidence;
  let groupPage = 1, groupTimer, groupRequest, groupKey, groupBatch = false;

  function node(tag, value) {
    const element = document.createElement(tag);
    if (value !== undefined) element.textContent = value;
    return element;
  }

  function button(label, work) {
    const control = node('button', label);
    control.type = 'button';
    control.className = 'small';
    control.addEventListener('click', work);
    return control;
  }

  function control(label, input) {
    const field = node('label', label);
    field.append(input);
    return field;
  }

  function textField(name, length, value = '') {
    const input = node('input');
    Object.assign(input, {name, maxLength: length, value});
    return input;
  }

  function read(view, params = {}) {
    return api('/cooperation?' + new URLSearchParams({view, ...params}));
  }

  function edit(data) {
    return api('/cooperation', data);
  }

  function refreshMarkers(slot) {
    for (const control of document.querySelectorAll('.check-bookmark')) {
      if (control.dataset.slot === slot) control.setAttribute('aria-pressed', String(markers.get(slot)?.has(Number(control.dataset.check)) || false));
    }
  }

  function rememberState(slot, ids) {
    markers.set(slot, new Set(ids));
    refreshMarkers(slot);
  }

  function loadMarks(slot) {
    if (markers.has(slot)) return Promise.resolve();
    if (markerLoads.has(slot)) return markerLoads.get(slot);
    const current = epoch;
    const pending = read('marks', {slot}).then(({ids}) => {
      if (current === epoch && isRevealed()) rememberState(slot, ids);
    }).finally(() => { if (markerLoads.get(slot) === pending) markerLoads.delete(slot); });
    markerLoads.set(slot, pending);
    return pending;
  }

  function bookmark(slot, location) {
    if (!writable || !own.has(slot) || !Number.isInteger(location)) return '';
    const label = t('Check merken');
    const control = button('', async () => {
      control.disabled = true;
      try {
        await loadMarks(slot);
        if (!isRevealed()) return;
        const saved = markers.get(slot);
        const {marked} = await edit({action: saved.has(location) ? 'forget' : 'bookmark', slot, location});
        if (!isRevealed() || markers.get(slot) !== saved) return;
        if (marked) saved.add(location);
        else saved.delete(location);
        refreshMarkers(slot);
        if (visible(checks)) loadChecks();
      } catch (error) {
        control.title = error.message;
      } finally { control.disabled = false; }
    });
    control.classList.add('check-bookmark');
    control.dataset.slot = slot;
    control.dataset.check = location;
    control.setAttribute('aria-label', label);
    control.title = label;
    control.setAttribute('aria-pressed', String(markers.get(slot)?.has(location) || false));
    if (isRevealed()) loadMarks(slot).catch(() => {});
    return control;
  }

  function formAction(form, payload, result, message) {
    form.addEventListener('input', () => { form.dataset.dirty = '1'; });
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (!writable || !isRevealed()) return;
      const current = epoch;
      const submit = form.querySelector('button[type="submit"]');
      submit.disabled = true;
      try {
        await edit({...Object.fromEntries(new FormData(form)), ...payload});
        if (current !== epoch || !isRevealed()) return;
        delete form.dataset.dirty;
        result();
      } catch (error) { if (current === epoch) message.textContent = error.message; }
      finally { submit.disabled = false; }
    });
  }

  function saveButton(label) {
    const submit = node('button', label);
    submit.type = 'submit';
    return submit;
  }

  function taskRequest(copy, slot, kind = 'item', groupTask = false) {
    if (!writable || (!groupTask && !own.has(slot)) || (kind === 'item' && !Number.isInteger(copy.item_id))) return '';
    const details = node('details');
    details.className = 'round-task-request';
    const title = groupTask ? t('In gemeinsame Aufgaben übernehmen')
      : kind === 'item' ? t('Gemeinsam anfragen') : t('Check-Unterstützung anfragen');
    details.append(node('summary', title));
    details.addEventListener('toggle', () => {
      if (!details.open || details.children.length > 1) return;
      const form = node('form');
      const payload = {action: groupTask ? 'create_group_task' : 'create_task', kind, slot, location: copy.location_id};
      if (kind === 'item') {
        Object.assign(payload, {item: copy.item_id, finder: copy.finder});
        form.append(node('p', copy.item));
      } else {
        const title = textField('title', 100, t('Unterstützung bei einem Check'));
        title.required = true;
        form.append(control(t('Aufgabe oder Item'), title));
      }
      const world = node('input'), location = node('input');
      Object.assign(world, {name: 'show_world', type: 'checkbox', value: '1'});
      Object.assign(location, {name: 'show_location', type: 'checkbox', value: '1', disabled: kind === 'item'});
      if (kind === 'item') {
        form.append(control(t('Fundwelt mit der Gruppe teilen'), world));
        world.addEventListener('change', () => {
          location.disabled = !world.checked;
          if (location.disabled) location.checked = false;
        });
      }
      const message = node('p');
      message.setAttribute('role', 'status');
      form.append(control(t('Fundort mit der Gruppe teilen'), location), control(t('Beschreibung'), textField('note', 280)),
        saveButton(t('Aufgabe erstellen')), message);
      formAction(form, payload, () => {
        const created = node('p', groupTask ? t('In gemeinsame Aufgaben übernommen.') : t('Aufgabe erstellt.'));
        created.setAttribute('role', 'status');
        form.replaceWith(created);
        if (visible(tasks)) loadTasks();
      }, message);
      details.append(form);
    });
    return details;
  }

  function groupRow(copy) {
    const row = node('li');
    const text = node('div');
    text.style.borderInlineStartColor = window.HUB_UI.playerColor(copy.recipient_slot);
    let gain = t('Progressionsgewinn unbekannt');
    if (copy.gain) {
      const {checks, regions} = copy.gain;
      const parts = [];
      if (checks) parts.push(checks === 1 ? t('+1 Check') : t('+{v0} Checks', {v0: checks.toLocaleString(locale)}));
      if (regions) parts.push(regions === 1 ? t('+1 Bereich') : t('+{v0} Bereiche', {v0: regions.toLocaleString(locale)}));
      gain = parts.join(' · ') || t('Kein unmittelbarer Einzeleffekt');
    }
    text.append(node('strong', copy.item), node('small', t('Für {v0} · {v1}', {v0: copy.recipient_slot, v1: gain})));
    const world = node('details');
    world.append(node('summary', t('Fundwelt aufdecken')));
    disclose(world, () => {
      const evidence = node('div');
      const location = node('details');
      location.append(node('summary', t('Konkreten Fundort aufdecken')));
      disclose(location, () => node('p', copy.location));
      evidence.append(node('p', t('Findet: {v0}', {v0: copy.finder_slot})), location);
      return evidence;
    });
    row.append(text, world);
    if (copy.reachability === 'reachable' && copy.gain && (copy.gain.checks || copy.gain.regions)) {
      row.append(taskRequest(copy, copy.recipient_slot, 'item', true));
    }
    return row;
  }

  function stopGroup(clear = false) {
    clearTimeout(groupTimer);
    groupRequest?.abort();
    groupRequest = null;
    groupBatch = false;
    if (!group || !clear) return;
    groupPage = 1;
    groupKey = null;
    groupList.replaceChildren();
    groupSlots.querySelector('ul').replaceChildren();
    groupSlots.hidden = true;
    groupMessage.textContent = '';
    for (const option of groupFilter.options) option.removeAttribute('label');
    group.querySelector('[data-group-pagination]').hidden = true;
  }

  async function loadGroup(start = false) {
    if (!visible(group) || !isRevealed()) return;
    clearTimeout(groupTimer);
    groupRequest?.abort();
    const request = new AbortController();
    groupRequest = request;
    groupRefresh.disabled = true;
    const params = new URLSearchParams({reachability: groupFilter.value, page: groupPage});
    try {
      const {rows, slots, available, counts, page, pages} = await api('/group?' + params, start ? {} : null, request.signal);
      if (request.signal.aborted || !isRevealed() || !visible(group)) return;
      const working = slots.some(slot => slot.state === 'loading' || slot.state === 'waiting');
      const busy = slots.some(slot => slot.state === 'busy');
      if (start) groupBatch = working;
      const queueNext = groupBatch && !working && slots.some(slot => slot.state === 'idle');
      if (!working) groupBatch = false;
      groupMessage.textContent = !available ? t('Keine verifizierten Itemplatzierungen verfügbar.')
        : working ? t('Gruppenanalyse läuft …')
        : busy ? analysisReasons.busy
        : groupFilter.value === 'reachable' && !rows.length && counts.unknown
          ? t('Bei {v0} offenen Items ist die Erreichbarkeit unbekannt.', {v0: counts.unknown.toLocaleString(locale)})
        : rows.length ? '' : t('Keine passenden offenen Items für Mitspieler.');
      for (const option of groupFilter.options) {
        option.label = option.text + (available ? ' · ' + counts[option.value].toLocaleString(locale) : '');
      }
      const key = JSON.stringify(rows);
      if (key !== groupKey) {
        groupList.replaceChildren(...rows.map(groupRow));
        groupKey = key;
      }
      groupPage = page;
      groupPrev.disabled = page === 1;
      groupNext.disabled = page === pages;
      group.querySelector('[data-group-page]').textContent = t('Seite {v0} von {v1}', {v0: page, v1: pages});
      group.querySelector('[data-group-pagination]').hidden = pages <= 1;
      groupSlots.hidden = !slots.length;
      const slotStates = {
        ready: t('Bereit'), idle: t('Analyse ausstehend'), loading: t('Berechnung läuft …'),
        waiting: t('Berechnung läuft …'), busy: t('Analyse ausstehend'),
      };
      groupSlots.querySelector('ul').replaceChildren(...slots.map(slot => {
        const status = slot.inventory_stale ? t('Der Inventarstand ist veraltet.')
          : slot.state === 'ready' && !slot.singles_complete ? t('Die Analyse ist unvollständig.')
          : slotStates[slot.state] || analysisReasons[slot.reason] || t('Status unbekannt');
        const at = slot.observed_at ? new Date(slot.observed_at * 1000).toLocaleString(locale) : '';
        return node('li', [slot.slot, status, at].filter(Boolean).join(' · '));
      }));
      groupRefresh.disabled = working || queueNext;
      groupTimer = setTimeout(() => loadGroup(queueNext), working || queueNext ? 2000 : 30000);
    } catch (error) {
      if (request.signal.aborted) return;
      if (error.status === 403) stopGroup(true);
      groupMessage.textContent = error.message;
      groupRefresh.disabled = false;
      groupBatch = false;
    }
  }

  function editCheck(row, slot) {
    const detail = node('details');
    const form = node('form');
    const mark = node('select');
    mark.name = 'mark';
    for (const [value, label] of Object.entries(marks)) mark.add(new Option(label, value, false, value === row.mark));
    const message = node('p');
    form.append(control(t('Persönliche Markierung'), mark), control(t('Private Notiz'), textField('note', 280, row.note)),
      saveButton(t('Speichern')), message);
    formAction(form, {action: 'edit_check', slot, location: row.id}, loadChecks, message);
    detail.append(node('summary', t('Markierung und Notiz')), form);
    return detail;
  }

  function renderChecks() {
    if (!checkData || !isRevealed()) return;
    const {checks: rows, newly_reachable: newlyReachable} = checkData;
    const term = query(checkSearch.value), filter = checkFilter.value;
    const slot = checkSlot.value;
    checkMessage.textContent = t('Gemerkt {v0} · Offen {v1} · Erledigt {v2}', {
      v0: rows.length, v1: rows.filter(row => row.status === 'open').length, v2: rows.filter(row => row.status === 'checked').length,
    });
    if (newlyReachable) checkMessage.append(' · ', t('Neu logisch erreichbar: {v0}', {v0: newlyReachable}));
    const visibleRows = rows.filter(row => query((row.name || '') + ' ' + (row.region || '')).includes(term) &&
      (filter === 'all' || filter === row.status || filter === 'later' && row.mark === 'later' || filter === 'reachable' && row.reachable));
    bookmarkView(visibleRows, row => {
      const item = node('li');
      const text = node('div');
      const status = row.status === 'checked' ? t('Serverbestätigt erledigt') : row.status === 'open' ? t('Offen') : t('Status unbekannt');
      const logic = row.status === 'checked' ? '' : row.reachable === true ? t('Logisch erreichbar')
        : row.reachable === false ? t('Logisch nicht erreichbar') : t('Analysestand unbekannt oder veraltet');
      const labels = [status, row.stale ? t('Veralteter Datenstand') : '', logic, marks[row.mark]].filter(Boolean).join(' · ');
      text.append(node('strong', row.name || t('Unbekannter Fundort')), node('small', [row.region, labels].filter(Boolean).join(' · ')));
      if (row.note) text.append(node('p', row.note));
      item.append(text);
      if (writable) {
        item.append(bookmark(slot, row.id), editCheck(row, slot));
        if (row.name) item.append(taskRequest({location_id: row.id}, slot, 'check'));
      }
      return item;
    }, {scope: slot, limit: checkLimit, more: checkMore, empty: t('Keine passenden gemerkten Checks.')});
    refreshMarkers(slot);
  }

  async function loadChecks() {
    if (!checks || !isRevealed()) return;
    const slot = checkSlot.value;
    const active = ++checksSequence;
    try {
      const data = await read('checks', {slot});
      if (active !== checksSequence || !isRevealed()) return;
      checkData = data;
      rememberState(slot, data.ids);
      renderChecks();
    } catch (error) {
      if (active === checksSequence && isRevealed()) checkMessage.textContent = error.message;
    }
  }

  function taskAction(task, action, label, optional) {
    return button(label, async event => {
      const active = epoch;
      const control = event.currentTarget;
      control.disabled = true;
      try {
        await edit({action, task: task.id, ...(optional || {})});
        if (active === epoch && isRevealed()) loadTasks();
      } catch (error) { if (active === epoch) taskMessage.textContent = error.message; }
      finally { control.disabled = false; }
    });
  }

  function taskComments(task) {
    const section = node('details');
    const list = node('ul');
    const message = node('p');
    section.append(node('summary', t('Aufgabenhinweise')), list, message);
    async function update() {
      const active = epoch;
      try {
        const data = await read('comments', {task: task.id});
        if (active !== epoch || !isRevealed() || !section.open) return;
        list.replaceChildren(...data.comments.map(comment => node('li', comment.username + ' · ' + comment.note)));
      } catch (error) { if (active === epoch) message.textContent = error.message; }
    }
    section.addEventListener('toggle', () => { if (section.open) update(); });
    if (writable) {
      const form = node('form'), input = textField('note', 280);
      input.required = true;
      form.append(control(t('Kurzer Hinweis'), input), saveButton(t('Hinzufügen')));
      formAction(form, {action: 'comment', task: task.id}, () => { form.reset(); update(); }, message);
      section.append(form);
    }
    return section;
  }

  function taskRow(task) {
    const item = node('li');
    const title = node('div');
    const time = new Date(task.created_at * 1000).toLocaleString(locale);
    const slotLabel = task.slot === task.creator ? '' : task.slot;
    title.append(node('strong', task.title), node('small', [kinds[task.kind], task.creator, slotLabel, time].filter(Boolean).join(' · ')));
    if (task.slot) title.style.borderInlineStartColor = window.HUB_UI.playerColor(task.slot);
    if (task.note) title.append(node('p', task.note));
    const evidence = [states[task.status], task.assignee];
    if (task.found) evidence.push(t('Fund beobachtet: {v0}/{v1}', {v0: Math.min(task.found, task.quantity), v1: task.quantity}));
    if (task.sent) evidence.push(t('Sendung beobachtet: {v0}/{v1}', {v0: Math.min(task.sent, task.quantity), v1: task.quantity}));
    if (task.fulfilled) evidence.push(t('Alle gewünschten Exemplare bestätigt'));
    if (task.received) evidence.push(t('Empfang vom Server bestätigt: {v0}/{v1}', {v0: Math.min(task.received, task.quantity), v1: task.quantity}));
    if (task.world) evidence.push(task.world);
    if (task.location) evidence.push(task.location);
    title.append(node('small', evidence.filter(Boolean).join(' · ')));
    item.append(title);
    if (writable) {
      const actions = node('div');
      actions.className = 'row round-task-actions';
      if (!task.assignee && task.status !== 'done') actions.append(taskAction(task, 'take', t('Bearbeitung übernehmen')));
      if (task.assigned_to_me && task.status !== 'done') actions.append(taskAction(task, 'release', t('Bearbeitung abgeben')));
      if (task.mine || task.assigned_to_me) actions.append(task.status === 'done'
        ? taskAction(task, 'status', t('Wieder öffnen'), {status: 'open'})
        : taskAction(task, 'status', t('Als erledigt markieren'), {status: 'done'}));
      if (task.mine) {
        actions.append(taskAction(task, 'withdraw', t('Aufgabe zurückziehen')));
        const editor = node('details'), form = node('form');
        editor.append(node('summary', t('Aufgabe bearbeiten')), form);
        form.append(control(t('Beschreibung'), textField('note', 280, task.note)));
        if (task.stream_allowed) {
          const stream = node('input');
          Object.assign(stream, {name: 'stream_safe', type: 'checkbox', value: '1', checked: Boolean(task.stream_safe)});
          form.append(control(t('Für den Stream-Modus freigeben'), stream));
        }
        form.append(saveButton(t('Speichern')));
        formAction(form, {action: 'edit_task', task: task.id}, loadTasks, taskMessage);
        item.append(editor);
      }
      if (actions.children.length) item.append(actions);
    }
    item.append(taskComments(task));
    return item;
  }

  async function loadTasks() {
    if (!isRevealed()) return;
    const active = ++tasksSequence;
    try {
      const data = await read('tasks', {page: taskPage});
      if (active !== tasksSequence || !isRevealed()) return;
      taskCount.textContent = data.open_count ? ' · ' + t('{v0} offen', {v0: data.open_count}) : '';
      taskList.replaceChildren(...data.tasks.map(taskRow));
      taskMessage.textContent = data.tasks.length ? '' : t('Keine gemeinsamen Aufgaben.');
      taskPrev.disabled = taskPage === 1;
      taskNext.disabled = !data.more;
      tasks.querySelector('[data-task-pagination]').hidden = taskPage === 1 && !data.more;
    } catch (error) {
      if (active === tasksSequence && isRevealed()) taskMessage.textContent = error.message;
    }
  }

  function consent(value) {
    epoch++;
    checksSequence++;
    tasksSequence++;
    panel.querySelectorAll('[data-cooperation-content]').forEach(part => { part.hidden = !value; });
    panel.querySelectorAll('[data-cooperation-locked]').forEach(part => { part.hidden = value; });
    if (value) {
      if (visible(group)) loadGroup();
      if (visible(checks)) loadChecks();
      if (visible(tasks)) loadTasks();
    } else {
      stopGroup(true);
      markers.clear();
      markerLoads.clear();
      checkData = null;
      taskList.replaceChildren();
      bookmarkView?.([], null);
      taskCount.textContent = taskMessage.textContent = '';
      if (checkMessage) checkMessage.textContent = '';
    }
  }

  checks?.addEventListener('toggle', () => { if (visible(checks)) loadChecks(); });
  group?.addEventListener('toggle', () => { if (visible(group)) loadGroup(); else stopGroup(); });
  groupRefresh?.addEventListener('click', () => loadGroup(true));
  groupFilter?.addEventListener('change', () => {
    groupPage = 1;
    groupKey = null;
    groupList.replaceChildren();
    loadGroup();
  });
  groupPrev?.addEventListener('click', () => { groupPage--; loadGroup(); });
  groupNext?.addEventListener('click', () => { groupPage++; loadGroup(); });
  tasks.addEventListener('toggle', () => { if (visible(tasks)) loadTasks(); });
  const filterChecks = () => { checkLimit = 40; renderChecks(); };
  checkSearch?.addEventListener('input', filterChecks);
  checkFilter?.addEventListener('change', filterChecks);
  checkMore?.addEventListener('click', () => { checkLimit += 40; renderChecks(); });
  checkSlot?.addEventListener('change', () => { checkLimit = 40; checkData = null; checkList.replaceChildren(); loadChecks(); });
  taskPrev.addEventListener('click', () => { taskPage--; loadTasks(); });
  taskNext.addEventListener('click', () => { taskPage++; loadTasks(); });
  if (taskCreate) {
    taskCreate.elements.kind.addEventListener('change', () => {
      const asking = taskCreate.elements.kind.value === 'item';
      taskCreate.querySelector('[data-task-quantity]').hidden = !asking;
      taskCreate.elements.slot.required = asking;
    });
    formAction(taskCreate, {action: 'create_task'}, () => {
      taskCreate.reset();
      taskCreate.elements.kind.dispatchEvent(new Event('change'));
      taskCreate.closest('details').open = false;
      taskPage = 1;
      loadTasks();
    }, taskMessage);
  }
  document.addEventListener('hub:round-players-visible', () => {
    if (visible(group)) loadGroup();
    if (visible(checks)) loadChecks();
    if (visible(tasks)) loadTasks();
  });
  document.addEventListener('visibilitychange', () => {
    if (visible(group)) loadGroup();
    else if (document.hidden) stopGroup();
  });
  document.addEventListener('hub:round-data', event => {
    const evidence = JSON.stringify(event.detail);
    if (lastEvidence === evidence || !writable || !isRevealed()) return;
    lastEvidence = evidence;
    const editable = section => !section.querySelector('form[data-dirty], .round-cooperation-list details[open]');
    if (visible(checks) && editable(checks)) loadChecks();
    if (visible(tasks) && editable(tasks)) loadTasks();
  });
  consent(isRevealed());
  return {bookmark, taskRequest, consent};
};
