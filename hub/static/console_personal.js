/* Private settings, notifications and visit summary over existing console requests. */
window.HUB_CONSOLE_PERSONAL = (root, api, legacyEnabled) => {
  const {t, locale} = window.HUB_I18N;
  const matrix = root.querySelector('[data-notification-grid]');
  const legacy = root.querySelector('#console-notifications');
  const message = root.querySelector('[data-notification-message]');
  const notice = root.querySelector('#console-personal-notice');
  const visit = document.getElementById('round-visit');
  const categories = {
    progression: t('Eigene Progression-Items'), other: t('Sonstige eigene Items'), checks: t('Neu erreichbare gemerkte Checks'),
    requests: t('Gemeinsame Item-Anfragen'), goals: t('Erreichte Spielziele'), deathlinks: 'DeathLink', connection: t('Verbindungsunterbrechungen'),
  };
  const channels = {site: t('Website'), browser: t('Browser'), sound: t('Ton')};
  const id = root.dataset.user + ':' + root.dataset.base;
  let settings, cursor, updates, audio, noticeDb, disposed = false, acknowledgement, visitLoading = false;

  const element = (tag, text) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const setLegacy = () => {
    if (legacy && settings) legacy.checked = ['progression', 'other'].every(kind => settings[kind].browser)
      && window.Notification?.permission === 'granted';
  };
  const emptySettings = () => Object.fromEntries(Object.keys(categories).map(kind => [kind,
    Object.fromEntries(Object.keys(channels).map(channel => [channel, false]))]));

  function draw() {
    if (!matrix || !settings) return;
    matrix.replaceChildren(...Object.entries(categories).map(([kind, label]) => {
      const field = element('fieldset');
      field.append(element('legend', label));
      for (const [channel, title] of Object.entries(channels)) {
        const wrapper = element('label');
        const input = element('input');
        input.type = 'checkbox';
        input.checked = !!settings[kind][channel];
        input.disabled = channel === 'browser' && (!window.isSecureContext || !window.Notification || Notification.permission === 'denied')
          || channel === 'sound' && !window.AudioContext;
        input.setAttribute('aria-label', label + ' · ' + title);
        input.addEventListener('change', async () => {
          if (input.checked && channel === 'browser') input.checked = await permitBrowser();
          if (input.checked && channel === 'sound') input.checked = await enableAudio();
          settings[kind][channel] = input.checked;
          save();
        });
        wrapper.append(input, title);
        field.append(wrapper);
      }
      return field;
    }));
    setLegacy();
  }

  async function permitBrowser() {
    try { if (window.Notification && await Notification.requestPermission() === 'granted') return true; } catch {}
    message.textContent = t('Browserbenachrichtigungen sind hier nicht verfügbar.');
    return false;
  }

  async function enableAudio() {
    try {
      audio ??= new AudioContext();
      await audio.resume();
      return audio.state === 'running';
    } catch { return false; }
  }

  function save() {
    const form = new URLSearchParams({action: 'preferences'});
    for (const [kind, choices] of Object.entries(settings)) {
      for (const [channel, checked] of Object.entries(choices)) if (checked) form.set(kind + '.' + channel, '1');
    }
    const pending = (updates || Promise.resolve()).catch(() => {}).then(() => api('/personal', form));
    updates = pending;
    pending.catch(error => { if (!disposed) message.textContent = error.message; }).finally(() => {
      if (updates === pending) updates = null;
    });
    setLegacy();
  }

  legacy?.addEventListener('change', async () => {
    const checked = legacy.checked && await permitBrowser();
    settings ??= emptySettings();
    for (const kind of ['progression', 'other']) settings[kind].browser = checked;
    draw();
    save();
  });
  document.addEventListener('pointerdown', () => {
    if (!audio && settings && Object.values(settings).some(value => value.sound)) enableAudio();
  });

  function claim(batch) {
    if (!window.indexedDB) return Promise.resolve([]);
    noticeDb ??= new Promise((resolve, reject) => {
      const request = indexedDB.open('archipemanu-notices', 1);
      request.onupgradeneeded = () => request.result.createObjectStore('positions');
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    return noticeDb.then(db => new Promise((resolve, reject) => {
      const accepted = [];
      const tx = db.transaction('positions', 'readwrite');
      const store = tx.objectStore('positions');
      const get = store.get(id);
      get.onsuccess = () => {
        const positions = get.result || {};
        for (const notice of batch.sort((a, b) => a.seq - b.seq)) {
          const key = notice.kind + (notice.kind === 'checks' ? ':' + notice.slot : '');
          if (notice.seq <= (positions[key] || 0)) continue;
          accepted.push(notice);
          positions[key] = notice.seq;
        }
        store.put(positions, id);
      };
      tx.oncomplete = () => resolve(accepted);
      tx.onabort = tx.onerror = () => reject(tx.error);
    })).catch(() => []);
  }

  function show(items) {
    if (disposed || document.hidden) return;
    const text = events => events.length === 1 ? events[0].text
      : t('{v0} neue Meldungen · {v1}', {v0: events.length, v1: events.at(-1).text});
    const site = items.filter(item => settings[item.kind].site);
    if (site.length && notice) {
      notice.textContent = text(site);
      notice.hidden = false;
    }
    const browser = items.filter(item => settings[item.kind].browser);
    if (browser.length && window.Notification?.permission === 'granted') {
      try { new Notification(t('Archipelago Live-Konsole'), {body: text(browser), tag: id}); } catch {}
    }
    if (audio?.state === 'running' && items.some(item => settings[item.kind].sound)) {
      const tone = audio.createOscillator(), gain = audio.createGain();
      tone.frequency.value = 520;
      gain.gain.value = 0.045;
      tone.connect(gain).connect(audio.destination);
      tone.start();
      tone.stop(audio.currentTime + 0.14);
    }
  }

  const visitedTime = at => new Date(at * 1000).toLocaleString(locale);
  function renderVisit(data) {
    const status = visit.querySelector('[data-visit-status]');
    status.textContent = data.first ? t('Erster Besuch. Markiere diesen Stand als gesehen, um Änderungen ab jetzt zu sehen.')
      : t('Beobachtungszeitraum {v0} bis {v1}', {v0: visitedTime(data.since), v1: visitedTime(data.until)});
    if (data.gap) status.append(' · ', t('Aufzeichnung lückenhaft. Ereignisse können fehlen.'));
    const counts = Object.entries(data.counts).map(([kind, count]) => element('li', categories[kind] + ' · ' + count));
    if (data.checks !== null && data.checks > 0) counts.push(element('li', t('{v0} zusätzliche Gruppenchecks', {v0: data.checks})));
    if (data.synchronized) counts.push(element('li', t('{v0} frühere Items nachträglich synchronisiert', {v0: data.synchronized})));
    if (!data.first && !counts.length) counts.push(element('li', t('Keine neuen Ereignisse beobachtet.')));
    visit.querySelector('[data-visit-counts]').replaceChildren(...counts);
    visit.querySelector('[data-visit-events]').replaceChildren(...data.events.map(event => {
      const row = element('li');
      const player = [...document.querySelectorAll('[data-round-player]')].find(choice => choice.dataset.roundPlayer === event.slot);
      if (player) {
        const link = element('a', event.text);
        link.href = '#' + player.id;
        row.append(link);
      } else row.textContent = event.text;
      return row;
    }));
    acknowledgement = data.acknowledgement;
    visit.querySelector('[data-visit-seen]').disabled = !acknowledgement;
    return data.first || Object.keys(data.counts).length || data.checks > 0 || data.synchronized > 0;
  }

  async function loadVisit(open = false) {
    if (!visit || visitLoading || disposed || document.hidden || visit.closest('[data-round-panel]')?.hidden) return;
    visitLoading = true;
    try {
      const data = await api('/personal');
      if (!disposed && !document.hidden && renderVisit(data) && open) visit.open = true;
    } catch (error) { if (!disposed) visit.querySelector('[data-visit-status]').textContent = error.message; }
    finally { visitLoading = false; }
  }

  if (visit) {
    visit.addEventListener('toggle', () => { if (visit.open && !acknowledgement) loadVisit(); });
    visit.querySelector('[data-visit-seen]').addEventListener('click', async event => {
      if (document.hidden || !acknowledgement) return;
      const button = event.currentTarget;
      button.disabled = true;
      try {
        await api('/personal', new URLSearchParams({action: 'seen', acknowledgement}));
        acknowledgement = null;
        await loadVisit();
        visit.open = false;
      } catch (error) { visit.querySelector('[data-visit-status]').textContent = error.message; button.disabled = false; }
    });
    requestAnimationFrame(() => loadVisit(true));
    document.addEventListener('visibilitychange', () => { if (!acknowledgement) loadVisit(true); });
  }
  return {
    prepare(params) {
      params.set('notices', '1');
      if (cursor) for (const [key, value] of Object.entries(cursor)) params.set('notice_' + key, value);
    },
    async receive(data) {
      if (!data.notice_cursor || disposed) return;
      const serverPrefs = data.notice_preferences;
      if (!settings || !updates && serverPrefs && JSON.stringify(serverPrefs) !== JSON.stringify(settings)) {
        const first = !settings;
        settings = serverPrefs || emptySettings();
        if (first && !serverPrefs && legacyEnabled && window.Notification?.permission === 'granted') {
          for (const kind of ['progression', 'other']) settings[kind].browser = true;
          save();
        }
        draw();
      }
      cursor = data.notice_cursor;
      if (!document.hidden && data.notice_events?.length) show(await claim(data.notice_events));
    },
    stop() { disposed = true; if (audio) audio.close().catch(() => {}); },
  };
};
