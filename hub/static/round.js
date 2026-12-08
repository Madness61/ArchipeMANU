/* Round navigation and the current player sheet. */
(() => {
  const root = document.getElementById('round-center');
  if (!root) return;

  const $ = id => document.getElementById(id);
  const {t, locale} = window.HUB_I18N;
  const nav = [...root.querySelectorAll('[data-round-view]')];
  const panels = [...root.querySelectorAll('[data-round-panel]')];
  const choices = [...root.querySelectorAll('[data-round-player]')];
  const sheet = $('round-player-detail');
  const liveStatus = $('round-live-status');
  const teamSummary = liveStatus?.closest('.round-team-summary');
  const launch = $('round-server-start');
  const playerStates = new Map();
  const connection = $('round-player-connection');
  let latest;

  let view = 'play';
  let selected = choices.find(choice => choice.dataset.own) || choices[0];
  let busy = false;
  let authLost = false;
  let readFailures = 0;
  const number = value => value == null ? '—' : value.toLocaleString(locale);
  const ratio = (done, total) => number(done) + ' / ' + number(total);
  const percent = value => value == null ? '—' : number(value) + ' %';
  const goal = value => value === true ? t('Ziel erreicht') : value === false ? t('Ziel offen') : t('Zielstatus unbekannt');
  const observed = new Intl.DateTimeFormat(locale, {dateStyle: 'short', timeStyle: 'short'});

  function renderPlayer() {
    if (!selected || !sheet) return;
    const player = playerStates.get(selected.dataset.roundPlayer) || {};
    sheet.dataset.slot = selected.dataset.roundPlayer;
    sheet.style.setProperty('--player', window.HUB_UI.playerColor(sheet.dataset.slot));
    $('round-player-name').textContent = sheet.dataset.slot;
    $('round-player-avatar').textContent = sheet.dataset.slot.slice(0, 1).toUpperCase();
    $('round-player-game').textContent = selected.dataset.game;
    $('round-player-checks').textContent = player.checks == null ? '—'
      : player.total == null ? number(player.checks) : ratio(player.checks, player.total);
    $('round-player-received').textContent = number(player.received);
    $('round-player-percent').textContent = player.progress == null ? '' : '(' + percent(player.progress) + ')';
    const at = player.observed_at && new Date(player.observed_at);
    let observedText = '';
    if (at) {
      const values = {v0: observed.format(at)};
      observedText = player.stale ? t('Älterer Stand vom {v0}', values) : '';
    }
    $('round-player-observed').textContent = observedText;
    const badge = $('round-player-goal');
    badge.textContent = goal(player.goal);
    badge.classList.toggle('ok', player.goal === true);
    sheet.dataset.goal = player.goal === true ? 'reached' : player.goal === false ? 'open' : 'unknown';
    badge.title = player.stale ? t('Dieser Fortschrittsstand ist veraltet.') : '';
    for (const action of sheet.querySelectorAll('[data-player-yaml]')) action.hidden = action.dataset.playerYaml !== sheet.dataset.slot;
    const helper = $('round-analysis-open');
    if (helper) helper.hidden = !selected.dataset.own;
    sheet.dataset.own = selected.dataset.own || '';
    const completion = $('round-player-completion');
    if (completion) completion.hidden = !selected.dataset.own;
    window.HUB_CONNECTION?.render(connection, latest, sheet.dataset.slot, true);
  }

  function selectPlayer(choice) {
    if (!choice) return;
    const changed = sheet.dataset.slot !== choice.dataset.roundPlayer;
    selected = choice;
    choices.forEach(button => button.setAttribute('aria-pressed', String(button === selected)));
    renderPlayer();
    if (changed) document.dispatchEvent(new Event('hub:round-player'));
  }

  function openView() {
    let hash = location.hash.slice(1) || (root.dataset.phase === 'generating' ? 'gen' : '');
    try { hash = decodeURIComponent(hash); } catch {}
    const target = $(hash);
    if (hash === 'progress' || hash === 'round-progress') hash = 'players';
    if (hash === 'more' || hash === 'round-more') hash = 'manage';
    view = panels.some(panel => panel.dataset.roundPanel === hash)
      ? hash : target?.closest('[data-round-panel]')?.dataset.roundPanel || root.dataset.defaultView || 'play';
    panels.forEach(panel => { panel.hidden = panel.dataset.roundPanel !== view; });
    if (teamSummary) teamSummary.hidden = !['play', 'players'].includes(view);
    nav.forEach(link => {
      if (link.dataset.roundView === view) link.setAttribute('aria-current', 'page');
      else link.removeAttribute('aria-current');
    });
    if (target?.matches('[data-round-player]')) selectPlayer(target);
    for (let details = target?.closest('details'); details; details = details.parentElement?.closest('details')) {
      details.open = true;
    }
    if (target && !panels.includes(target)) {
      const destination = target.matches('[data-round-player]') && target.offsetParent === null ? sheet : target;
      requestAnimationFrame(() => destination.scrollIntoView({block: 'start'}));
    }
    if (view === 'players') document.dispatchEvent(new Event('hub:round-players-visible'));
    load();
  }

  window.addEventListener('hashchange', openView);
  nav.forEach((link, index) => link.addEventListener('keydown', event => {
    if (!['ArrowRight', 'ArrowLeft', 'Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    const next = event.key === 'Home' ? 0 : event.key === 'End' ? nav.length - 1
      : (index + (event.key === 'ArrowRight' ? 1 : -1) + nav.length) % nav.length;
    nav[next].focus();
    nav[next].click();
  }));
  root.addEventListener('click', event => {
    const setup = event.target.closest('[data-show-setup]');
    if (setup) {
      event.preventDefault();
      const box = $(setup.dataset.showSetup);
      box.hidden = !box.hidden;
      setup.setAttribute('aria-expanded', String(!box.hidden));
      if (!box.hidden) box.scrollIntoView({block: 'nearest'});
    }
    const player = event.target.closest('[data-round-player]');
    if (player) selectPlayer(player);
  });
  choices.forEach(choice => choice.style.setProperty('--player', window.HUB_UI.playerColor(choice.dataset.roundPlayer)));
  document.addEventListener('hub:player-colors', () => {
    choices.forEach(choice => choice.style.setProperty('--player', window.HUB_UI.playerColor(choice.dataset.roundPlayer)));
    renderPlayer();
  });

  function render(data) {
    latest = data;
    if (data.player_colors) window.HUB_UI.setPlayerColors(data.player_colors);
    if (launch) {
      const text = window.HUB_UI.roomStartLabel(data.room_start);
      launch.hidden = !text;
      launch.textContent = data.room_start?.error || text;
    }
    if (!$('ap-console') && data.server) {
      for (const address of root.querySelectorAll('[data-round-host-address]')) {
        address.textContent = data.server.host + ':' + data.server.port;
      }
      for (const link of root.querySelectorAll('[data-round-room-link]')) {
        link.parentElement.hidden = !data.server.room_url;
        if (data.server.room_url) link.href = data.server.room_url;
        else link.removeAttribute('href');
      }
    }
    if (liveStatus) renderTeam(data);
    renderPlayers(data);
  }

  function renderTeam(data) {
    liveStatus.textContent = data.seed_matches === false
      ? t('Spieler oder Spiele des verknüpften Raums weichen von diesem Seed ab.')
      : data.updated_at
        ? data.stale ? t('Älterer Stand vom {v0}', {v0: observed.format(new Date(data.updated_at))})
          : t('Datenstand {v0}', {v0: observed.format(new Date(data.updated_at))})
        : t('Es liegen noch keine bestätigten Fortschrittsdaten vor.');
    $('round-checks').textContent = ratio(data.checks, data.total);
    $('round-percent').textContent = percent(data.progress);
    $('round-team-bar').style.width = Math.min(100, data.progress || 0) + '%';
    const unknownGoals = data.players.length - data.known_goals;
    $('round-goals').textContent = ratio(data.goals, data.players.length);
    if (unknownGoals) {
      const note = document.createElement('small');
      note.textContent = t('Unbekannt') + ': ' + number(unknownGoals);
      $('round-goals').append(note);
    }
  }

  function renderPlayers(data) {
    for (const player of data.players) playerStates.set(player.name, player);
    for (const choice of choices) {
      const player = playerStates.get(choice.dataset.roundPlayer) || {};
      choice.querySelector('[data-player-percent]').textContent = player.progress == null ? '' : percent(player.progress);
      choice.querySelector('[data-player-goal]').textContent = goal(player.goal);
      choice.title = player.stale ? t('Dieser Fortschrittsstand ist veraltet.') : '';
      choice.dataset.goal = player.goal === true ? 'reached' : player.goal === false ? 'open' : 'unknown';
      window.HUB_CONNECTION?.badge(choice.querySelector('[data-player-presence]'), data.slot_status?.[player.name]?.state);
    }
    renderPlayer();
    document.dispatchEvent(new CustomEvent('hub:round-data', {detail: data.item_version}));
  }

  async function load() {
    if (!root.dataset.live || busy || authLost || document.hidden) return;
    busy = true;
    try {
      const url = new URL(root.dataset.live, location.href);
      if (view === 'players' && connection?.open && !connection.hidden) url.searchParams.set('diagnosis', '1');
      const response = await fetch(url, {cache: 'no-store'});
      const data = await response.json();
      if (response.status === 401) {
        authLost = true;
        window.HUB_AUTH_REQUIRED?.(data.login_url);
      }
      if (!response.ok) throw new Error(data.error || t('Die Anfrage konnte nicht abgeschlossen werden.'));
      readFailures = 0;
      render(data);
    } catch (error) {
      readFailures = Math.min(readFailures + 1, 2);
      latest = window.HUB_CONNECTION?.stale(latest);
      for (const choice of choices) window.HUB_CONNECTION?.badge(choice.querySelector('[data-player-presence]'),
        latest?.slot_status?.[choice.dataset.roundPlayer]?.state);
      renderPlayer();
      if (liveStatus) liveStatus.textContent = error.message;
    } finally {
      busy = false;
    }
  }

  async function poll() {
    await load();
    if (!authLost && (root.dataset.phase !== 'completed' || !playerStates.size)) setTimeout(poll, 8000 * 2 ** readFailures);
  }
  document.addEventListener('hub:console-state', event => {
    if (event.detail.events?.some(entry => entry.kind === 'items' || entry.packet_type === 'Goal')) load();
  });
  connection?.addEventListener('toggle', () => { if (connection.open) load(); });
  document.addEventListener('hub:item-receipt', event => {
    if (!connection) return;
    connection.dataset.pendingSlot = event.detail.pending ? event.detail.slot : '';
    renderPlayer();
  });
  selectPlayer(selected);
  openView();
  if (root.dataset.live) setTimeout(poll, 8000);
})();
