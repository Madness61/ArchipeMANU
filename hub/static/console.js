(() => {
  const root = document.getElementById('ap-console');
  if (!root) return;
  const openPopout = document.getElementById('console-open-popout');
  const compact = document.body.classList.contains('console-popout');
  let popoutWindow, openingPopout = false, useBrowserWindow = false;
  function openBrowserWindow(url) {
    const popup = window.open('', '_blank', 'popup,width=360,height=550,resizable=yes');
    if (popup) {
      popup.opener = null;
      popup.location.replace(url);
      popoutWindow = popup;
    }
    return popup;
  }
  openPopout?.addEventListener('click', async event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    if (popoutWindow && !popoutWindow.closed) {
      event.preventDefault();
      popoutWindow.focus();
      return;
    }
    if (useBrowserWindow || !window.documentPictureInPicture) {
      if (openBrowserWindow(openPopout.href)) {
        event.preventDefault();
        document.getElementById('console-popout-error').hidden = true;
      }
      return;
    }
    event.preventDefault();
    if (openingPopout) return;
    openingPopout = true;
    try {
      popoutWindow = await window.documentPictureInPicture.requestWindow({width:360, height:550});
      const doc = popoutWindow.document;
      const frame = doc.createElement('iframe');
      frame.title = doc.title = window.HUB_I18N.t('Archipelago Live-Konsole');
      frame.src = openPopout.href;
      frame.allowFullscreen = true;
      frame.style.cssText = 'display:block;width:100%;height:100vh;border:0';
      doc.body.style.margin = '0';
      doc.body.append(frame);
    } catch {
      popoutWindow?.close();
      useBrowserWindow = true;
      document.getElementById('console-popout-error').hidden = !!openBrowserWindow(openPopout.href);
    } finally {
      openingPopout = false;
    }
  });
  const log = document.getElementById('console-log');
  const empty = document.getElementById('console-empty');
  const error = document.getElementById('console-error');
  const commandError = document.getElementById('console-command-error');
  const send = document.querySelector('#console-command button[type=submit]');
  const kind = document.getElementById('console-kind');
  const source = document.getElementById('console-source');
  const search = document.getElementById('console-search');
  const searchScope = document.getElementById('console-search-scope');
  const older = document.getElementById('console-older');
  const archived = root.dataset.archived === '1';
  const streaming = root.dataset.stream === '1';
  const streamChat = document.getElementById('stream-chat');
  const playerConnection = document.getElementById('console-player-connection');
  const connectionSlot = playerConnection?.querySelector('[data-connection-slot]');
  const slotKey = 'hub.connection.slot.v1:' + root.dataset.user + ':' + root.dataset.base;
  if (connectionSlot) {
    try {
      const saved = localStorage.getItem(slotKey);
      if ([...connectionSlot.options].some(option => option.value === saved)) connectionSlot.value = saved;
    } catch {}
  }
  const overview = document.getElementById('popout-overview');
  const modes = [...document.querySelectorAll('[data-popout-mode]')];
  const fullscreen = document.getElementById('popout-fullscreen');
  const modeKey = 'hub.console.mode.v1:' + root.dataset.user;
  const overviewKey = 'hub.console.overview.v1:' + root.dataset.user;
  const {t, locale} = window.HUB_I18N;
  let dashboardVersion = '', dashboardSummary, dashboardRevision, dashboardDue = 0;
  if (overview) {
    function showMode(mode) {
      const position = log.scrollTop;
      overview.hidden = mode !== 'dashboard';
      for (const button of modes) button.setAttribute('aria-pressed', String(button.dataset.popoutMode === mode));
      log.scrollTop = position;
      if (playerConnection) playerConnection.classList.toggle('overview-visible', !overview.hidden && overview.open);
    }
    let mode = 'console';
    try {
      mode = localStorage.getItem(modeKey) || 'console';
      overview.open = localStorage.getItem(overviewKey) !== 'closed';
    } catch {}
    showMode(mode === 'dashboard' ? 'dashboard' : 'console');
    for (const button of modes) button.addEventListener('click', () => {
      showMode(button.dataset.popoutMode);
      try { localStorage.setItem(modeKey, button.dataset.popoutMode); } catch {}
      if (!overview.hidden && overview.open) load();
    });
    overview.addEventListener('toggle', () => {
      if (playerConnection) playerConnection.classList.toggle('overview-visible', !overview.hidden && overview.open);
      try { localStorage.setItem(overviewKey, overview.open ? 'open' : 'closed'); } catch {}
      if (overview.open && !overview.hidden) load();
    });
    fullscreen.hidden = !document.fullscreenEnabled;
    fullscreen.addEventListener('click', async () => {
      const status = document.getElementById('popout-fullscreen-status');
      try {
        await (document.fullscreenElement ? document.exitFullscreen() : document.documentElement.requestFullscreen());
        status.hidden = true;
      } catch {
        status.textContent = t('Vollbild ist in diesem Fenster nicht verfügbar.');
        status.hidden = false;
      }
    });
    document.addEventListener('fullscreenchange', () => {
      fullscreen.textContent = document.fullscreenElement ? t('Vollbild verlassen') : t('Vollbild');
    });
  }

  function renderDashboard(data) {
    if (!overview || overview.hidden || !overview.open) return;
    if (data.dashboard) dashboardSummary = data.dashboard;
    if (data.dashboard_version) dashboardVersion = data.dashboard_version;
    const summary = dashboardSummary;
    if (!summary) return;
    const presence = summary.players.map(player => data.slot_status?.[player.name]?.state || 'unknown');
    const revision = JSON.stringify([dashboardVersion, presence]);
    if (revision === dashboardRevision) return;
    dashboardRevision = revision;
    const number = value => value == null ? '—' : value.toLocaleString(locale);
    const percent = value => value == null ? '—' : number(value) + ' %';
    overview.querySelector('[data-popout-progress]').textContent = percent(summary.progress);
    overview.querySelector('[data-popout-goals]').textContent = summary.known_goals
      ? number(summary.goals) + ' / ' + number(summary.players.length) : '—';
    overview.querySelector('[data-popout-deaths]').textContent = number(summary.deathlinks);
    const notes = [];
    if (summary.goals_reached) notes.push(t('Alle Spielziele erreicht'));
    if (summary.completed) notes.push(t('Historischer Stand'));
    if (!streaming && !summary.completed && presence.some(state => !['connected', 'disconnected'].includes(state))) {
      notes.push(t('Spielclient-Verbindungsstatus derzeit nicht bestätigt.'));
    }
    else if (summary.stale) notes.push(t('Fortschrittsdaten fehlen oder sind veraltet'));
    if (summary.known_goals && summary.known_goals < summary.players.length) {
      notes.push(t('{v0} Zielstatus unbekannt', {v0: number(summary.players.length - summary.known_goals)}));
    }
    if (summary.mixed) notes.push(t('DeathLinks aus mehreren Spieldurchläufen'));
    else if (summary.incomplete && summary.deathlinks != null) notes.push(t('Lücken in der DeathLink-Aufzeichnung'));
    if (summary.unassigned) notes.push(t('{v0} DeathLinks ohne Slotzuordnung', {v0: number(summary.unassigned)}));
    const quality = overview.querySelector('[data-popout-quality]');
    quality.hidden = !notes.length;
    quality.textContent = notes.join(' · ');
    const list = overview.querySelector('.popout-players');
    list.replaceChildren(...summary.players.map((player, index) => {
      const li = document.createElement('li');
      li.style.setProperty('--player', window.HUB_UI.playerColor(player.name));
      const heading = document.createElement('div');
      const name = document.createElement('strong');
      name.textContent = player.name;
      const game = document.createElement('span');
      game.textContent = player.game;
      heading.append(name, game);
      const checks = document.createElement('div');
      checks.textContent = t('{v0} / {v1} Checks', {v0: number(player.checks), v1: number(player.total)}) + ' · ' + percent(player.progress);
      if (player.stale && player.progress != null) checks.append(' · ', t('Veraltet'));
      li.append(heading, checks);
      if (player.progress != null) {
        const bar = document.createElement('progress');
        bar.max = 100;
        bar.value = player.progress;
        bar.setAttribute('aria-label', t('Check-Fortschritt'));
        li.append(bar);
      }
      const facts = document.createElement('div');
      facts.className = 'popout-player-facts';
      const progressFacts = document.createElement('span');
      progressFacts.textContent = (player.goal === true ? t('Ziel erreicht') : player.goal === false ? t('Ziel offen') : t('Zielstatus unbekannt'))
        + ' · ' + t('{v0} DeathLinks', {v0: number(player.deaths)});
      facts.append(progressFacts);
      li.append(facts);
      if (!streaming && !summary.completed && ['connected', 'disconnected'].includes(presence[index])) {
        const status = document.createElement('span');
        status.className = 'player-status popout-presence';
        status.dataset.presence = presence[index];
        status.setAttribute('role', 'img');
        status.setAttribute('aria-label', presence[index] === 'connected' ? t('Spielclient verbunden') : t('Spielclient nicht verbunden'));
        status.title = status.getAttribute('aria-label');
        heading.prepend(status);
      }
      return li;
    }));
  }
  const preferenceKey = 'hub.console.filters.v1:' + root.dataset.user + ':' + root.dataset.base + (streaming ? ':stream' : '');
  const sourceKey = 'hub.console.source.v1:' + root.dataset.user + (streaming ? ':stream' : '');
  const notice = document.getElementById('console-new');
  const technical = document.getElementById('console-technical');
  const hints = document.getElementById('console-hints');
  const hintKey = 'hub.console.hints:' + root.dataset.user;
  let hintMode, hintSaving, legacyEnabled = false;
  let unseen = 0, deathCursor = 0, deathFirst = 0, searchTimer;
  try {
    source.value = localStorage.getItem(sourceKey) === 'live' ? 'live' : 'all';
    const saved = JSON.parse(localStorage.getItem(preferenceKey) || '{}');
    if ([...kind.options].some(option => option.value === saved.kind)) kind.value = saved.kind;
    if (search && typeof saved.query === 'string') search.value = saved.query;
    if (technical) technical.checked = saved.technical === true;
    legacyEnabled = saved.notifications === true;
    if (streamChat) streamChat.checked = localStorage.getItem(preferenceKey + ':chat') !== '0';
  } catch {}
  const personal = !streaming && !archived ? window.HUB_CONSOLE_PERSONAL?.(root, api, legacyEnabled) : null;
  function showSearchScope() {
    searchScope.hidden = source.value !== 'live' || !search.value.trim();
  }
  showSearchScope();
  const quickFilters = [...root.querySelectorAll('[data-console-filter]')];
  function syncFilters() {
    quickFilters.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.consoleFilter === kind.value)));
  }
  quickFilters.forEach(button => button.addEventListener('click', () => {
    kind.value = button.dataset.consoleFilter;
    kind.dispatchEvent(new Event('change'));
  }));
  kind.addEventListener('change', syncFilters);
  syncFilters();
  function savePreferences() {
    try { localStorage.setItem(preferenceKey, JSON.stringify({kind: kind.value, technical: technical?.checked, query: search?.value || '', ...(legacyEnabled ? {notifications: true} : {})})); } catch {}
  }
  log.addEventListener('scroll', () => { if (nearBottom()) { unseen = 0; notice.hidden = true; } });
  notice?.addEventListener('click', () => { log.scrollTop = log.scrollHeight; unseen = 0; notice.hidden = true; });
  const nearBottom = () => log.scrollHeight - log.scrollTop - log.clientHeight < (compact ? 40 : 90);
  let following = true, resumePending = false, away = false;
  log.addEventListener('scroll', () => {
    if (log.clientHeight) following = nearBottom();
  });
  const followLatest = () => {
    if (following && log.clientHeight) log.scrollTop = log.scrollHeight;
  };
  new ResizeObserver(followLatest).observe(log);
  document.addEventListener('hub:round-view', event => {
    if (event.detail !== 'play') { away = true; return; }
    if (!away) return;
    away = false;
    requestAnimationFrame(followLatest);
    if (archiveLoaded) return;
    if (following && historyLoaded) {
      // Resume at the latest page even after more than one page of activity.
      generation++;
      clearHistory();
    }
    if (fetching) resumePending = true;
    else load();
  });
  let cursor = 0, first = 0, generation = 0, fetching = false, sending=false, catalogVersion = 0, endpointId, authLost=false, archiveLoaded=false;
  let reading;
  let readFailures = 0;
  let historyLoaded = false;
  let olderEvents = false, olderDeaths = false;
  const ids = new Set();
  const labels = window.HUB_UI.consoleStates;
  const retrying = room => room.state === 'reconnecting' || room.state === 'temporarily_unavailable';
  const startingRoom = data => data?.room_connection?.state !== 'connected'
    && ['checking','starting'].includes(data?.room_start?.state);
  let players=new Map(),playerPattern=null,playerSignature='';
  function playerNode(name){
    const player=players.get(name),isLink=player&&!compact,link=document.createElement(isLink?'a':'strong');
    link.textContent=name;link.className='console-player-name';
    link.style.setProperty('--player', window.HUB_UI.playerColor(name));
    if(isLink){
      const roundPlayer = document.getElementById(player.anchor.replace('console-', 'round-'));
      link.href='#'+(roundPlayer?.id||player.anchor);link.dataset.userId=player.user_id;link.title=player.username;
      if(!roundPlayer)link.addEventListener('click',()=>{document.getElementById('console-player-list').open=true;});
    }
    return link;
  }
  function identify(values=[]){
    const signature=JSON.stringify(values);if(signature===playerSignature)return;playerSignature=signature;
    players=new Map(values.map(p=>[p.slot,p]));
    window.HUB_UI.setPlayerColors(values);
    const names=[...players.keys()].sort((a,b)=>b.length-a.length).map(name=>name.replace(/[.*+?^${}()|[\]\\]/g,'\\$&'));
    playerPattern=names.length?new RegExp('(?<![\\p{L}\\p{N}_])('+names.join('|')+')(?![\\p{L}\\p{N}_])','gu'):null;
    const list=document.getElementById('console-players');
    if(list)list.replaceChildren(...values.map(p=>{const row=document.createElement('li');row.id=p.anchor;
      const name=document.createElement('strong'),account=document.createElement('small');name.textContent=p.slot;
      name.className='console-player-name';name.style.setProperty('--player',window.HUB_UI.playerColor(p.slot));
      account.textContent=p.username+' · '+p.game;row.append(name,account);return row;}));
  }
  function messageText(target,content){
    if(!playerPattern){target.textContent=content;return;}
    let offset=0;
    for(const match of content.matchAll(playerPattern)){target.append(document.createTextNode(content.slice(offset,match.index)),playerNode(match[0]));offset=match.index+match[0].length;}
    target.append(document.createTextNode(content.slice(offset)));
  }
  const fail = (text) => { if(error.textContent!==text)error.textContent = text; error.hidden = !text; };
  function revokePopout() {
    personal?.stop();
    authLost = true;
    log.replaceChildren();
    if (overview) overview.hidden = true;
    if (playerConnection) playerConnection.hidden = true;
    for (const button of modes) button.disabled = true;
    if (send) document.getElementById('console-compose').hidden = true;
    older.disabled = true;
    kind.disabled = true;
    source.disabled = true;
    const state = document.getElementById('console-state');
    state.textContent = labels.disconnected;
    state.className = 'chip';
  }
  function clearHistory() {
    deathCursor = deathFirst = unseen = cursor = first = 0;
    notice.hidden = true;
    following = true;
    ids.clear();
    archiveLoaded = historyLoaded = false;
    olderEvents = olderDeaths = false;
    older.disabled = true;
    log.querySelectorAll(':scope > .console-line, :scope > .console-sync, :scope > .console-day').forEach(row => row.remove());
    empty.hidden = false;
  }
  let lastHubContact=null,hubReachable=null,lastData=null;
  const dateText=seconds=>seconds?new Date(seconds*1000).toLocaleString(window.HUB_I18N.locale):window.HUB_I18N.t('noch keiner');
  function diagnostics(data=lastData){
    const box=document.getElementById('console-diagnostics');if(!box)return;
    const fragment=document.createDocumentFragment();
    const line=(label,value)=>{const row=document.createElement('div'),name=document.createElement('strong'),detail=document.createElement('span');name.textContent=label;detail.textContent=value;row.append(name,detail);fragment.append(row);};
    if(data){
      const room=data.room_connection||data;
      line(window.HUB_I18N.t('Archipelago Live-Konsole'),labels[room.state]||room.state);
      if(data.recording?.automatic){
        line(window.HUB_I18N.t('Hintergrundleser'),data.recording.reader_name);
        if(room.slot)line(window.HUB_I18N.t('AP-Slot des Hintergrundlesers'),room.slot);
      }
      line(window.HUB_I18N.t('Letzter Konsolenkontakt'),dateText(room.last_contact));
      line(window.HUB_I18N.t('Nächster Reconnect-Versuch'),room.next_retry_at?dateText(room.next_retry_at):window.HUB_I18N.t('Keiner geplant'));
      if(room.retry_attempt)line(window.HUB_I18N.t('Verbindungsversuche'),room.retry_attempt.toLocaleString(window.HUB_I18N.locale));
      if(room.error)line(window.HUB_I18N.t('Letzter Verbindungsfehler'),room.error);
      if(data.recording?.last_event)line(window.HUB_I18N.t('Zuletzt aufgezeichnetes Item'),dateText(data.recording.last_event));
      for (const entry of data.technical_events || []) line(dateText(entry.at), entry.text);
    }
    line(window.HUB_I18N.t('ArchipeMANU-Backend'),hubReachable===false?window.HUB_I18N.t('Nicht erreichbar'):hubReachable?window.HUB_I18N.t('Erreichbar'):window.HUB_I18N.t('Wird geprüft'));
    line(window.HUB_I18N.t('Letzter erfolgreicher Kontakt'),dateText(lastHubContact));
    if(data){
      const web=data.webhost;
      if(web){
        line(window.HUB_I18N.t('Archipelago WebHost-API'),web.state==='not_linked'?window.HUB_I18N.t('Kein Raum verknüpft'):web.error|| (!web.last_success?window.HUB_I18N.t('Noch keine Daten'):web.stale?window.HUB_I18N.t('Veralteter Datenstand'):window.HUB_I18N.t('Aktueller Datenstand')));
        line(window.HUB_I18N.t('Letzter erfolgreicher API-Abruf'),dateText(web.last_success));
        line(window.HUB_I18N.t('Nächste API-Aktualisierung'),web.next_update?dateText(web.next_update):window.HUB_I18N.t('Keine Aktualisierung geplant'));
        const cacheLabels={fresh:window.HUB_I18N.t('Im Cache'),due:window.HUB_I18N.t('Aktualisierung fällig'),updating:window.HUB_I18N.t('Abruf läuft'),error:window.HUB_I18N.t('Abruf fehlgeschlagen')};
        line(window.HUB_I18N.t('API-Cache'),web.endpoints.length?web.endpoints.map(e=>e.endpoint+': '+cacheLabels[e.state]).join(' · '):window.HUB_I18N.t('Noch keine Daten'));
      }
      line(t('Lokaler Spielclient'),t('Unbekannt · keine zuverlässige technische Prüfung'));
    }
    box.replaceChildren(fragment);
  }
  async function api(path, form, signal) {
    let response;
    try{response = await fetch(root.dataset.base + path, form ? {method:'POST',body:form,headers:{'X-CSRF-Token':root.dataset.csrf},cache:'no-store'} : {cache:'no-store',signal});}
    catch(error){if (signal?.aborted) throw error;hubReachable=false;diagnostics();throw new Error(window.HUB_I18N.t('Der Hub ist nicht erreichbar. Der letzte Datenstand bleibt sichtbar.'));}
    hubReachable=true;
    if(response.ok)lastHubContact=Date.now()/1000;
    const data = await response.json().catch(() => ({error:response.status === 429 ? window.HUB_I18N.t('Zu viele Anfragen. Bitte kurz warten.') : window.HUB_I18N.t('Die Anfrage konnte nicht verarbeitet werden. Bitte gegebenenfalls erneut anmelden.')}));
    if(response.status===401){authLost=true;window.HUB_AUTH_REQUIRED?.(data.login_url);}
    if (!response.ok) {
      const message = data.error ? window.HUB_I18N.t(data.error) : window.HUB_I18N.t('Die Anfrage ist fehlgeschlagen.');
      const revoked = compact && (response.status === 401 || !form && [403,404,409].includes(response.status));
      if (revoked) revokePopout();
      if (revoked || response.status === 401) fail(message);
      throw new Error(message);
    }
    return data;
  }
  const compareRows = (a, b) => Number(a.dataset.at) - Number(b.dataset.at)
    || a.dataset.eventId.localeCompare(b.dataset.eventId, 'en', {numeric:true});

  function insertRows(container, additions) {
    const existing = [...container.children].filter(row => row.hasAttribute('data-event-id'));
    let position = 0;
    for (const row of additions.sort(compareRows)) {
      while (position < existing.length && compareRows(existing[position], row) <= 0) position++;
      container.insertBefore(row, existing[position] || null);
    }
  }

  function append(entries, prepend=false, live=false) {
    if (!entries.length) return;
    let added = 0;
    const additions = [];
    const batches = new Map();
    const t = window.HUB_I18N.t, locale = window.HUB_I18N.locale;
    entries.forEach(entry => {
      if (ids.has(entry.id)) return;
      ids.add(entry.id);
      added++;
      const line = document.createElement('div');
      line.className = 'console-line console-' + entry.kind;
      line.dataset.at = entry.at;
      line.dataset.eventId = String(entry.id);
      if (entry.has_cause === false) line.dataset.pendingDeath = entry.id.split(':')[1];
      if (entry.flags & 1) line.classList.add('console-progression');
      if (entry.packet_type === 'Goal') line.classList.add('console-goal');
      if (entry.hint_key && entry.visibility === 'personal') line.dataset.privateHint = entry.hint_key;
      if (entry.hint_key && entry.visibility === 'team') {
        log.querySelectorAll(`[data-private-hint="${CSS.escape(entry.hint_key)}"]`).forEach(node => node.remove());
      }
      if (entry.for_me) line.classList.add('console-for-me');
      else if (compact && live && entry.source === 'live' && entry.from_me) line.classList.add('console-own-live');
      line.dataset.text = entry.text.toLocaleLowerCase(window.HUB_I18N.locale);
      const historical = entry.source === 'received_items';
      const shownAt = entry.found_at ?? (historical ? null : entry.at);
      const stamp = document.createElement(shownAt == null ? 'span' : 'time');
      stamp.className = 'console-stamp';
      if (shownAt != null) {
        const shown = new Date(shownAt * 1000);
        stamp.dateTime = shown.toISOString();
        stamp.textContent = shown.toLocaleTimeString(locale, {hour:'2-digit', minute:'2-digit', second:'2-digit', hour12:false});
      } else {
        stamp.textContent = '—';
      }
      const evidence = [];
      if (historical && entry.found_at == null) evidence.push(t('Nachträglich bestätigt · Fundzeit unbekannt'));
      evidence.push((historical ? t('Synchronisiert um {v0}', {v0: dateText(entry.synchronized_at ?? entry.at)})
        : t('Vom Hub aufgezeichnet: ') + dateText(entry.at)));
      if (entry.receipt_index != null) {
        evidence.push(t('Empfangsreihenfolge für diesen Slot: {v0}', {v0:(entry.receipt_index + 1).toLocaleString(locale)}));
      }
      if (entry.receipt_observed_at) evidence.push(t('Empfang bestätigt') + ' · ' + dateText(entry.receipt_observed_at));
      stamp.title = evidence.join('\n');
      stamp.setAttribute('aria-label', stamp.title);
      const text = document.createElement('span');
      if(entry.delivery){
        const route=document.createElement('span');route.className='console-item-route';
        const sender=playerNode(entry.delivery.sender.name),recipient=playerNode(entry.delivery.recipient.name),item=document.createElement('button');
        item.type='button';
        item.addEventListener('click', () => {
          const query=document.getElementById('live-item-query');
          if (query) {
            query.value=entry.delivery.item;
            query.dispatchEvent(new Event('input', {bubbles:true}));
            document.getElementById('live-item-search').requestSubmit();
            document.getElementById('live-item-finder').scrollIntoView({block:'nearest'});
          } else {
            window.open(root.dataset.round + '?item_search=' + encodeURIComponent(entry.delivery.item) + '#play', '_blank', 'noopener');
          }
        });
        item.textContent=entry.delivery.item;item.className='console-item-name';
        route.append(sender,document.createTextNode(' → '),recipient,document.createTextNode(': '),item);
        const place=document.createElement('small');place.className='console-item-place';place.textContent=entry.delivery.location.name+' · '+entry.delivery.sender.game;
        text.append(route,place);
      }else if(entry.connection_role==='text_client'){
        text.textContent=entry.text;
        text.title=entry.server_text;
        text.className='muted';
      }else messageText(text,entry.text);
      if(entry.visibility==='personal'){
        const privateLabel=document.createElement('small');privateLabel.className='console-private-label';privateLabel.textContent=window.HUB_I18N.t('Nur für dich')+(entry.actor?' · '+entry.actor.slot:'');text.append(privateLabel);
      }
      line.append(stamp,text);
      if (entry.sync_batch) {
        if (!batches.has(entry.sync_batch)) batches.set(entry.sync_batch, {rows: [], count: entry.sync_count, first: entry.sync_first});
        batches.get(entry.sync_batch).rows.push(line);
      } else {
        additions.push(line);
      }
    });
    if (!added) return;
    const previousHeight = log.scrollHeight;
    const previousTop = log.scrollTop;
    const atBottom = log.clientHeight ? nearBottom() : following;
    const logTop = log.getBoundingClientRect().top;
    const anchor = prepend ? [...log.querySelectorAll('.console-line, .console-sync > summary')]
      .find(line => line.getBoundingClientRect().bottom > logTop) : null;
    const anchorTop = anchor?.getBoundingClientRect().top;
    for (const [id, batch] of batches) {
      let group = log.querySelector(`.console-sync[data-event-id="${CSS.escape(String(id))}"]`);
      if (!group) {
        group = document.createElement('details');
        group.className = 'console-sync';
        group.dataset.at = batch.rows[0].dataset.at;
        group.dataset.eventId = id;
        const more = document.createElement('button');
        more.type = 'button';
        more.textContent = older.textContent;
        more.addEventListener('click', () => load(true));
        group.append(document.createElement('summary'), document.createElement('div'), more);
        additions.push(group);
      }
      const [summary, items, more] = group.children;
      insertRows(items, batch.rows);
      summary.textContent = t('{v0} frühere Items synchronisiert', {v0: batch.count.toLocaleString(locale)});
      more.hidden = items.firstElementChild.dataset.eventId === String(batch.first);
    }
    // Keep disclosed batches and existing rows in place across polls and pagination.
    insertRows(log, additions);
    const calendar = new Intl.DateTimeFormat(locale, {dateStyle:'long'});
    let day = '';
    for (const row of log.querySelectorAll(':scope > [data-event-id]')) {
      const current = calendar.format(Number(row.dataset.at) * 1000);
      const divider = row.previousElementSibling;
      if (current !== day) {
        const label = divider?.classList.contains('console-day') ? divider : document.createElement('div');
        label.className = 'console-day';
        if (label.textContent !== current) label.textContent = current;
        if (!label.isConnected) row.before(label);
      } else if (divider?.classList.contains('console-day')) divider.remove();
      day = current;
    }
    empty.hidden = ids.size > 0;
    if (prepend) log.scrollTop = anchor ? previousTop + anchor.getBoundingClientRect().top - anchorTop
      : previousTop + log.scrollHeight - previousHeight;
    else if (atBottom) log.scrollTop = log.scrollHeight;
    else if (live && added) {
      unseen += added;
      notice.hidden = false;
      notice.textContent = unseen === 1 ? window.HUB_I18N.t('1 neues Ereignis')
        : window.HUB_I18N.t('{v0} neue Ereignisse', {v0: unseen.toLocaleString(window.HUB_I18N.locale)});
    }
  }
  async function load(previous=false, background=false) {
    if (fetching || authLost || searchTimer || hintSaving) return;
    const requestGeneration = generation;
    fetching = true;
    const request = new AbortController();
    reading = request;
    try {
      const params = new URLSearchParams({kind:kind.value, source:source.value, q:search.value.trim()});
      if (!technical?.checked) params.set('quiet', '1');
      if (streaming) {
        params.set('stream', '1');
        if (!streamChat.checked) params.set('chat', '0');
      }
      if (!previous) personal?.prepare(params);
      if (background) params.set('notices_only', '1');
      if (playerConnection?.open) params.set('diagnosis', '1');
      if (overview?.open && !overview.hidden && (performance.now() >= dashboardDue || !dashboardSummary)) {
        params.set('dashboard', '1');
        if (dashboardVersion) params.set('dashboard_version', dashboardVersion);
        dashboardDue = performance.now() + 8000;
      }
      if (previous) {
        // ID 1 excludes exhausted streams while the other stream pages backwards.
        params.set('before', olderEvents ? first : 1);
        params.set('death_before', olderDeaths ? deathFirst : 1);
      } else {
        if (cursor) params.set('after', cursor);
        if (deathCursor) params.set('death_after', deathCursor);
        if (!streaming && !background && deathCursor) {
          for (const row of [...log.querySelectorAll('[data-pending-death]')].slice(-100)) {
            params.append('pending_death', row.dataset.pendingDeath);
          }
        }
      }
      const data = await api('/data?' + params, null, request.signal);
      readFailures = 0;
      if (requestGeneration !== generation || authLost) return;
      if (compact && String(data.viewer_id) !== root.dataset.user) {
        revokePopout();
        throw new Error(window.HUB_I18N.t('Dieses Popout gehört zu einer anderen Anmeldung. Öffne es erneut.'));
      }
      if (!background && hints) {
        const changed = hintMode !== undefined && hintMode !== data.hints;
        hintMode = hints.value = data.hints;
        hints.disabled = false;
        if (changed) {
          clearHistory();
          return;
        }
      }
      await personal?.receive(data);
      if (requestGeneration !== generation || authLost || background) return;
      lastData=data;
      diagnostics(data);
      if(data.recording){
        const recording=data.recording;
        const recordError=document.getElementById('recording-error');
        if(recordError){
          const warning=recording.console_state==='action_required' ? recording.error : '';
          if(recordError.textContent!==warning)recordError.textContent=warning;
          recordError.hidden=!warning;
        }
      }
      const changedCatalog = historyLoaded && (catalogVersion !== data.catalog_version || endpointId !== data.endpoint_id);
      catalogVersion = data.catalog_version;
      endpointId=data.endpoint_id;
      const serverRow=document.getElementById('console-server-row');
      const noServer=document.getElementById('console-no-server');
      const autoPort=document.getElementById('console-auto-port');
      const roomSettings=document.getElementById('console-room-settings');
      if(serverRow)serverRow.hidden=!data.server || startingRoom(data) && data.server.auto_port;
      if(noServer)noServer.hidden=!!data.server || startingRoom(data);
      if(autoPort)autoPort.hidden=!data.server?.auto_port;
      if(roomSettings)roomSettings.hidden=!data.server;
      if(send)send.disabled=sending||!data.server||startingRoom(data);
      for (const link of document.querySelectorAll('[data-round-room-link]')) {
        const url = data.server?.room_url;
        link.parentElement.hidden = !url;
        if (url) link.href = url;
        else link.removeAttribute('href');
      }
      if(data.server){
        const address=data.server.host+':'+data.server.port;
        for (const node of document.querySelectorAll('#console-server-address, [data-round-host-address]')) node.textContent = address;
        for(const [id,value] of [['server-host',data.server.host],['server-port',data.server.port]]){const node=document.getElementById(id);if(node)node.textContent=String(value);}
        if(data.server.auto_port)document.querySelectorAll('.hosting-fields input[name=port]').forEach(input=>{
          if(input.value===input.defaultValue){input.value=String(data.server.port);input.defaultValue=input.value;}
        });
      }
      if (changedCatalog) {
        clearHistory();
        return;
      }
      const state = document.getElementById('console-state');
      const shared=data.room_connection||data;
      const launch=data.room_start;
      const showLaunch=shared.state!=='connected' && (['checking','starting','error'].includes(launch?.state)
        || (launch?.state==='reachable' && ['connecting','disconnected','not_started'].includes(shared.state)));
      identify(data.players);
      renderDashboard(data);
      if (streaming) {
        const tasks = document.getElementById('stream-tasks');
        const list = tasks.querySelector('ul');
        const items = data.stream_tasks || [];
        tasks.hidden = items.length === 0;
        list.replaceChildren(...items.map(task => {
          const row = document.createElement('li');
          row.textContent = [task.slot, task.title, task.note].filter(Boolean).join(' · ');
          return row;
        }));
      }
      window.HUB_CONNECTION?.render(playerConnection, data);
      const stateLabel=archived ? window.HUB_I18N.t('Protokoll archiviert')
        : showLaunch ? window.HUB_UI.roomStartLabel(launch)
        : !streaming && !data.server ? window.HUB_I18N.t('Wartet auf Raumverbindung')
        : (labels[shared.state] || shared.state) + (shared.state === 'connected' && shared.transport ? ' · ' + shared.transport.toUpperCase() : '');
      if(state.textContent!==stateLabel)state.textContent=stateLabel;
      state.className = 'chip ' + (shared.state === 'connected' || showLaunch && launch.state==='reachable'
        ? 'ok' : showLaunch && launch.state==='error' || ['error','action_required'].includes(shared.state) ? 'err' : '');
      document.dispatchEvent(new CustomEvent('hub:console-state',{detail:data}));
      fail(archived ? '' : showLaunch ? launch.error || '' : retrying(shared) ? '' : shared.error || '');
      for (const [id, cause] of Object.entries(data.supplied_causes || {})) {
        const row = log.querySelector('[data-pending-death="' + CSS.escape(id) + '"]');
        if (row) {
          row.lastElementChild.append(': ' + cause);
          delete row.dataset.pendingDeath;
          followLatest();
        }
      }
      append([...data.events, ...(data.deathlinks || []).map(entry => ({...entry, id: 'deathlink:' + entry.id}))],previous,historyLoaded && !previous);
      if (previous || !deathCursor) olderDeaths = (data.deathlinks?.length || 0) >= data.limit;
      if (previous || !cursor) olderEvents = data.events.length >= data.limit;
      if (data.deathlinks?.length) {
        deathFirst = deathFirst ? Math.min(deathFirst, data.deathlinks[0].id) : data.deathlinks[0].id;
        if (!previous) deathCursor = data.deathlink_cursor;
      }
      historyLoaded = true;
      if (data.events.length) {
        first = first ? Math.min(first,data.events[0].id) : data.events[0].id;
        if (!previous) cursor = data.cursor;
      }
      older.disabled = !olderEvents && !olderDeaths;
      if (archived) archiveLoaded = true;
    } catch (e) {
      if (request.signal.aborted) return;
      readFailures = Math.min(readFailures + 1, 4);
      if (lastData && !authLost) {
        const stale = window.HUB_CONNECTION.stale(lastData);
        renderDashboard(stale);
        window.HUB_CONNECTION.render(playerConnection, stale);
      }
      if (requestGeneration === generation) fail(e.message);
    }
    finally {
      fetching = false;
      if (reading === request) reading = null;
      if (resumePending && !away) {
        resumePending = false;
        load();
      }
    }
  }
  playerConnection?.addEventListener('toggle', () => { if (playerConnection.open) load(); });
  connectionSlot?.addEventListener('change', () => {
    try { localStorage.setItem(slotKey, connectionSlot.value); } catch {}
    window.HUB_CONNECTION.render(playerConnection, lastData);
  });
  async function post(path,form,showError=fail) {
    showError('');
    try { await api(path,form); await load(); return true; }
    catch(e) { showError(e.message); return false; }
  }
  document.getElementById('recording-start')?.addEventListener('submit',async event=>{
    event.preventDefault();const form=event.currentTarget,values=new FormData(form),button=form.querySelector('button[type=submit]');
    form.elements.password.value='';button.disabled=true;
    const indicator=document.getElementById('console-state');indicator.textContent=labels.connecting;indicator.className='chip warn';
    try{await post('/recording/start',values);}finally{values.delete('password');button.disabled=false;}
  });
  document.getElementById('console-command')?.addEventListener('submit',async event => {
    event.preventDefault();
    if(sending)return;
    sending=true;
    const form = event.currentTarget;
    const values = new FormData(form);
    const original=values.get('text');
    const submit=form.querySelector('[type=submit]');if(submit)submit.disabled=true;
    const showError=text=>{commandError.textContent=text;commandError.hidden=!text;};
    try {
      if (await post('/command',values,showError)) {
        if (/^[!/]/.test(original) && !/^\/connect\b/i.test(original)) {
          if (commands.at(-1) !== original) commands.push(original);
          commands = commands.slice(-50); historyPosition = commands.length;
          try { sessionStorage.setItem(historyKey, JSON.stringify(commands)); } catch {}
        }
        if (form.elements.namedItem('text').value === original) {
          form.elements.namedItem('text').value='';
          try { sessionStorage.removeItem(draftKey); } catch {}
        }
      }
    }
    finally{sending=false;if(submit)submit.disabled=!lastData?.server||startingRoom(lastData);}
  });
  function reloadHistory() {
    showSearchScope();
    generation++;
    clearHistory();
    load();
  }
  technical?.addEventListener('change', () => { savePreferences(); reloadHistory(); });
  kind.addEventListener('change',() => {
    savePreferences();
    reloadHistory();
  });
  source.addEventListener('change', () => {
    try { localStorage.setItem(sourceKey, source.value); } catch {}
    reloadHistory();
  });
  window.addEventListener('storage', event => {
    if (event.key !== sourceKey) return;
    source.value = event.newValue === 'live' ? 'live' : 'all';
    reloadHistory();
  });
  hints?.addEventListener('change', async () => {
    hintSaving = hints.disabled = true;
    generation++;
    reading?.abort();
    clearHistory();
    try {
      const data = await api('/personal', new URLSearchParams({action: 'hints', mode: hints.value}));
      hintMode = hints.value = data.hints;
      try { localStorage.setItem(hintKey, JSON.stringify([data.hints, Date.now()])); } catch {}
    } catch (error) {
      hints.value = hintMode;
      fail(error.message);
    } finally {
      hintSaving = hints.disabled = false;
      archiveLoaded = false;
      load();
    }
  });
  window.addEventListener('storage', event => {
    if (!hints || event.key !== hintKey) return;
    reading?.abort();
    archiveLoaded = false;
    reloadHistory();
  });
  search?.addEventListener('input',() => {
    showSearchScope();
    savePreferences();
    generation++;
    clearTimeout(searchTimer);
    searchTimer=setTimeout(() => {
      searchTimer = null;
      reloadHistory();
    }, 300);
  });
  older.addEventListener('click',() => load(true));
  streamChat?.addEventListener('change', () => {
    try { localStorage.setItem(preferenceKey + ':chat', streamChat.checked ? '1' : '0'); } catch {}
    if (!streamChat.checked && kind.value === 'chat') kind.value = 'all';
    const chat = kind.querySelector('option[value="chat"]');
    chat.disabled = !streamChat.checked;
    quickFilters.find(button => button.dataset.consoleFilter === 'chat').hidden = !streamChat.checked;
    syncFilters();
    reloadHistory();
  });
  if (streamChat && !streamChat.checked) streamChat.dispatchEvent(new Event('change'));
  // Commands are inserted into the composer. Selection never sends a request.
  const composer=document.getElementById('console-message'),menu=document.getElementById('console-command-menu'),toggle=document.getElementById('console-command-toggle');
  const draftKey='hub.console.draft.v1:'+root.dataset.user+':'+root.dataset.base+(compact?':popout':'');
  const historyKey = draftKey + ':commands';
  let commands = [], historyPosition = 0, commandDraft = '';
  if (composer) {
    try { commands = JSON.parse(sessionStorage.getItem(historyKey) || '[]').filter(value => typeof value === 'string').slice(-50); } catch {}
  }
  document.getElementById('popout-stream')?.addEventListener('click', event => {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey || streaming) return;
    authLost = true;
    generation++;
    reading?.abort();
    personal?.stop();
    lastData = dashboardSummary = null;
    commands = [];
    commandDraft = '';
    try { sessionStorage.removeItem(draftKey); sessionStorage.removeItem(historyKey); } catch {}
    root.replaceChildren();
    overview?.replaceChildren();
  });
  historyPosition = commands.length;
  composer?.addEventListener('keydown', event => {
    if (!['ArrowUp','ArrowDown'].includes(event.key) || !commands.length || !menu?.hidden) return;
    if (event.key === 'ArrowUp' && composer.selectionStart !== 0 && historyPosition === commands.length) return;
    event.preventDefault();
    if (historyPosition === commands.length) commandDraft = composer.value;
    historyPosition = Math.max(0, Math.min(commands.length, historyPosition + (event.key === 'ArrowUp' ? -1 : 1)));
    composer.value = commands[historyPosition] ?? commandDraft;
    composer.dispatchEvent(new Event('input', {bubbles:true}));
    showCommands(false);
  });
  if(composer){try{if(!composer.value)composer.value=sessionStorage.getItem(draftKey)||'';}catch{}composer.addEventListener('input',()=>{try{sessionStorage.setItem(draftKey,composer.value);}catch{}});}
  const choices=menu?[...menu.querySelectorAll('[data-insert-command]')]:[];
  const showCommands=open=>{if(!menu)return;menu.hidden=!open;toggle.setAttribute('aria-expanded',String(open));};
  const filterCommands=()=>{
    if(!composer)return;
    const query=composer.value.trim().toLowerCase();
    const isCommand=query.startsWith('/')||query.startsWith('!');
    choices.forEach(button=>button.hidden=isCommand&&!button.dataset.insertCommand.trim().startsWith(query));
    showCommands(isCommand&&!query.includes(' ')&&choices.some(b=>!b.hidden)&&!choices.some(b=>b.dataset.insertCommand.trim()===query));
  };
  composer?.addEventListener('input',filterCommands);
  composer?.addEventListener('keydown',event=>{
    if(event.key==='Escape'){showCommands(false);return;}
    if(event.key==='ArrowDown'&&menu&&!menu.hidden){event.preventDefault();choices.find(b=>!b.hidden)?.focus();}
  });
  toggle?.addEventListener('click',()=>{if(menu.hidden){choices.forEach(b=>b.hidden=false);showCommands(true);choices[0]?.focus();}else{showCommands(false);composer.focus();}});
  choices.forEach(button=>{
    button.addEventListener('click',()=>{composer.value=button.dataset.insertCommand;showCommands(false);composer.focus();composer.setSelectionRange(composer.value.length,composer.value.length);});
    button.addEventListener('keydown',event=>{
      if(event.key==='Escape'){event.preventDefault();showCommands(false);composer.focus();}
      if(['ArrowDown','ArrowUp','Home','End'].includes(event.key)){
        event.preventDefault();const visible=choices.filter(b=>!b.hidden),i=visible.indexOf(button);
        visible[event.key==='Home'?0:event.key==='End'?visible.length-1:(i+(event.key==='ArrowDown'?1:-1)+visible.length)%visible.length]?.focus();
      }
    });
  });
  document.getElementById('console-command')?.addEventListener('submit',()=>showCommands(false));
  async function poll() {
    if (authLost || archiveLoaded) return;
    const background = document.hidden || Boolean(root.closest('[data-round-panel]')?.hidden);
    if (!background || personal) await load(false, background);
    if (!authLost && !archiveLoaded) setTimeout(poll, (background ? 6000 : 2000) * 2 ** readFailures);
  }
  document.addEventListener('visibilitychange', () => {
    if (!document.hidden && !root.closest('[data-round-panel]')?.hidden && !archiveLoaded) load();
  });
  poll();
})();
