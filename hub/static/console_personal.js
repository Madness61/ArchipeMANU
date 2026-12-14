/* Private settings, notifications and visit summary over existing console requests. */
window.HUB_CONSOLE_PERSONAL = (root, api, legacyEnabled) => {
  const {t, locale} = window.HUB_I18N;
  const matrix = root.querySelector('[data-notification-grid]');
  const message = root.querySelector('[data-notification-message]');
  const notice = root.querySelector('#console-personal-notice');
  const visit = document.getElementById('round-visit');
  const categories = {
    progression: t('Eigene Progression-Items'), other: t('Sonstige eigene Items'), checks: t('Neu erreichbare gemerkte Checks'),
    requests: t('Gemeinsame Item-Anfragen'), goals: t('Erreichte Spielziele'), deathlinks: 'DeathLink', connection: t('Verbindungsunterbrechungen'),
  };
  const channels = {site: t('Website'), browser: t('Browser'), sound: t('Ton')};
  const id = root.dataset.user + ':' + root.dataset.base;
  let settings, cursor, updates, audio, noticeDb, disposed = false, acknowledgement, visitLoading = false, visitMore = false;

  const element = (tag, text) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    return node;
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
        if (input.disabled && channel === 'browser' && !message.textContent) {
          message.textContent = !window.Notification || !window.isSecureContext
            ? t('Browserbenachrichtigungen sind hier nicht verfügbar.')
            : t('Benachrichtigungen sind im Browser blockiert. Erlaube sie in den Website-Einstellungen.');
        }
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

  function save(legacy = false) {
    const form = new URLSearchParams({action: 'preferences'});
    if (legacy) form.set('legacy', '1');
    for (const [kind, choices] of Object.entries(settings)) {
      for (const [channel, checked] of Object.entries(choices)) if (checked) form.set(kind + '.' + channel, '1');
    }
    const pending = (updates || Promise.resolve()).catch(() => {}).then(() => api('/personal', form));
    updates = pending;
    pending.then(data => {
      if (legacy && updates === pending && !disposed) {
        settings = data.preferences;
        draw();
      }
    }).catch(error => { if (!disposed) message.textContent = error.message; }).finally(() => {
      if (updates === pending) updates = null;
    });
  }

  document.addEventListener('pointerdown', () => {
    if (!audio && settings && Object.values(settings).some(value => value.sound)) enableAudio();
  });

  const visible = () => !document.hidden && !root.closest('[data-round-panel]')?.hidden;

  function deliver(channel, pending) {
    const entries = Object.values(pending);
    if (!entries.length || disposed) return false;
    const count = entries.reduce((sum, entry) => sum + entry.count, 0);
    const latest = entries.sort((a, b) => a.at - b.at).at(-1).text;
    const text = count === 1 ? latest : t('{v0} neue Meldungen · {v1}', {v0: count, v1: latest});
    if (channel === 'site' && visible() && notice) {
      notice.textContent = text;
      notice.hidden = false;
      return true;
    }
    if (channel === 'browser' && window.Notification?.permission === 'granted') {
      try {
        new Notification(t('Archipelago Live-Konsole'), {body: text, tag: id});
        return true;
      } catch {}
    }
    if (channel === 'sound' && audio?.state === 'running') {
      try {
        const tone = audio.createOscillator(), gain = audio.createGain();
        tone.frequency.value = 520;
        gain.gain.value = 0.045;
        tone.connect(gain).connect(audio.destination);
        tone.start();
        tone.stop(audio.currentTime + 0.14);
        return true;
      } catch {}
    }
    return false;
  }

  function process(batch, allowed) {
    if (!window.indexedDB) return Promise.resolve(false);
    noticeDb ??= new Promise((resolve, reject) => {
      const request = indexedDB.open('archipemanu-notices', 1);
      request.onupgradeneeded = () => request.result.createObjectStore('positions');
      request.onsuccess = () => resolve(request.result);
      request.onerror = () => reject(request.error);
    });
    return noticeDb.then(db => new Promise((resolve, reject) => {
      const tx = db.transaction('positions', 'readwrite');
      const store = tx.objectStore('positions');
      const get = store.get(id);
      get.onsuccess = () => {
        if (disposed) { tx.abort(); return; }
        const previous = get.result || {};
        const positions = previous.positions || previous;
        const pending = previous.pending || {};
        for (const [channel] of Object.entries(channels)) {
          const bucket = pending[channel] ||= {};
          for (const kind of Object.keys(bucket)) {
            if (!settings[kind]?.[channel] || !allowed.includes(kind)) delete bucket[kind];
          }
          for (const item of batch) {
            if (!settings[item.kind]?.[channel] || !allowed.includes(item.kind)) continue;
            const key = item.kind + (item.kind === 'checks' ? ':' + item.slot : '');
            const position = channel + ':' + key;
            if (item.seq <= (positions[position] || positions[key] || 0)) continue;
            const prior = bucket[item.kind];
            bucket[item.kind] = {count: (prior?.count || 0) + 1, text: item.text, at: Date.now()};
            positions[position] = item.seq;
          }
          if (deliver(channel, bucket)) pending[channel] = {};
        }
        // Each channel advances only after its messages were shown or queued.
        // The serialized transaction also deduplicates the regular tab and popout.
        store.put({positions, pending}, id);
      };
      tx.oncomplete = () => resolve(true);
      tx.onabort = tx.onerror = () => reject(tx.error);
    })).catch(() => {
      noticeDb = null;
      return false;
    });
  }

  let activeVisit = false, visitVersion, visibleVersion, visitEpoch = 0, visibleChecks;
  const present = () => visit && !disposed && !document.hidden && !visit.closest('[data-round-panel]')?.hidden;
  const visitedTime = at => new Date(at * 1000).toLocaleString(locale);
  function renderVisit(data) {
    const status = visit.querySelector('[data-visit-status]');
    status.textContent = data.first ? t('Erster Besuch. Ab jetzt werden Änderungen während deiner Abwesenheit angezeigt.')
      : t('Beobachtungszeitraum {v0} bis {v1}', {v0: visitedTime(data.since), v1: visitedTime(data.until)});
    if (data.gap) status.append(' · ', t('Aufzeichnung lückenhaft. Ereignisse können fehlen.'));
    if (data.more) status.append(' · ', t('Weitere Ereignisse stehen aus. Markiere diesen Abschnitt als gesehen, um den nächsten Abschnitt zu laden.'));
    const counts = Object.entries(data.counts).map(([kind, count]) => element('li', categories[kind] + ' · ' + count));
    if (data.checks !== null && data.checks > 0) counts.push(element('li', t('{v0} zusätzliche Gruppenchecks', {v0: data.checks})));
    if (data.synchronized) status.append(' · ', t('{v0} frühere Items nachträglich synchronisiert', {v0: data.synchronized}));
    if (data.synchronized_goals) status.append(' · ', t('{v0} frühere Spielziele nachträglich bestätigt', {v0: data.synchronized_goals}));
    if (!data.first && !counts.length) counts.push(element('li', t('Keine neuen Ereignisse beobachtet.')));
    const brief = visit.querySelector('[data-visit-brief]');
    brief.textContent = counts.map(row => row.textContent).join(' · ');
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
    visitMore = data.more;
    visit.querySelector('[data-visit-seen]').disabled = !acknowledgement;
  }

  async function loadVisit(enter = false) {
    if (!present() || visitLoading || visitMore) return;
    const epoch = visitEpoch, version = visibleVersion;
    visitLoading = true;
    try {
      const data = await api('/personal');
      if (!present() || epoch !== visitEpoch) return;
      // Preserve the arrival summary while advancing only visible visits.
      if (enter || data.more) {
        renderVisit(data);
        visit.open = data.more || location.hash === '#round-visit';
      }
      if (!data.more) {
        await api('/personal', new URLSearchParams({action:'seen', acknowledgement:data.acknowledgement}));
        visitVersion = version;
      }
    } catch (error) {
      if (present()) visit.querySelector('[data-visit-status]').textContent = error.message;
    } finally {
      visitLoading = false;
      if (epoch !== visitEpoch && present()) loadVisit(true);
    }
  }

  if (visit) {
    const updatePresence = () => {
      if (activeVisit === present()) return;
      activeVisit = present();
      visitEpoch++;
      if (activeVisit) loadVisit(true);
    };
    visit.querySelector('[data-visit-seen]').addEventListener('click', async event => {
      if (!present() || !acknowledgement) return;
      if (!visitMore) { visit.open = false; return; }
      const button = event.currentTarget;
      button.disabled = true;
      try {
        await api('/personal', new URLSearchParams({action:'seen', acknowledgement}));
        visitMore = false;
        await loadVisit(true);
      } catch (error) { visit.querySelector('[data-visit-status]').textContent = error.message; }
      finally { button.disabled = false; }
    });
    document.addEventListener('hub:round-view', updatePresence);
    document.addEventListener('visibilitychange', updatePresence);
    document.addEventListener('hub:round-checks', event => {
      if (present()) visibleChecks = event.detail;
    });
    document.addEventListener('hub:console-state', event => {
      if (!present() || !event.detail.notice_cursor) return;
      visibleVersion = JSON.stringify([event.detail.notice_cursor,visibleChecks]);
      if (activeVisit && visibleVersion !== visitVersion) loadVisit();
    });
    requestAnimationFrame(updatePresence);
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
          save(true);
        }
        draw();
      }
      const enabled = Object.values(settings).some(value => Object.values(value).some(Boolean));
      if ((enabled || noticeDb) ? await process(data.notice_events || [], data.notice_allowed || []) : true) {
        cursor = data.notice_cursor;
      }
    },
    stop() { disposed = true; if (audio) audio.close().catch(() => {}); },
  };
};
