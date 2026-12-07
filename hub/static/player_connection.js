(() => {
  const {t, locale} = window.HUB_I18N;
  const labels = {
    connected: t('Spielclient verbunden'),
    disconnected: t('Spielclient nicht verbunden'),
    unknown: t('Verbindungsstatus unbekannt'),
    stale: t('Verbindungsstand veraltet')
  };
  const clock = new Intl.DateTimeFormat(locale, {dateStyle: 'short', timeStyle: 'short'});
  const date = value => value ? clock.format(new Date(typeof value === 'number' ? value * 1000 : value)) : '';
  const servers = {
    reachable: t('Erreichbar'),
    unreachable: t('Beim letzten Versuch nicht erreichbar'),
    port_changed: t('Serverport hat sich geändert'),
    checking: t('Wird geprüft'),
    unconfirmed: t('Erreichbarkeit nicht bestätigt'),
    unknown: t('Unbekannt')
  };
  const recommendations = {
    address_missing: t('Bitte den Host, die aktuelle Serveradresse mit Port zu hinterlegen.'),
    server_address: t('Kopiere die aktuelle Adresse in den Spielclient. Wenn der Server weiterhin nicht erreichbar ist, frage den Host.'),
    reader: t('Bitte den Host, die gemeinsame Raumverbindung zu prüfen. Du kannst direkt im Spielclient weiterspielen, solange er verbunden ist.'),
    tracker: t('Prüfe den letzten Tracker-Abruf und aktualisiere ihn in der Statistik.')
  };
  const children = (box, selector) => box.querySelector(selector);
  const setText = (node, text) => { if (node.textContent !== text) node.textContent = text; };

  function badge(node, state = 'unknown') {
    if (!node) return;
    node.dataset.presence = state;
    setText(node, labels[state]);
  }

  function render(box, data, selected, followingPlayer = false) {
    if (!box || !data) return;
    const actions = [...box.querySelectorAll('[data-connection-actions]')];
    const picker = children(box, '[data-connection-slot]');
    const slot = selected || picker?.value || actions[0]?.dataset.connectionActions;
    const own = actions.some(row => row.dataset.connectionActions === slot);
    if (followingPlayer) box.hidden = !own;
    if (box.hidden) return;
    const presence = data.slot_status?.[slot] || {state: 'unknown'};
    if (own) badge(children(box, '[data-connection-status]'), presence.state);
    if (!box.open) return;
    const assessment = data.diagnosis;
    for (const action of actions) action.hidden = action.dataset.connectionActions !== slot;
    const address = children(box, '[data-connection-address]');
    address.hidden = !data.server || (!followingPlayer && !!document.getElementById('console-server-row') && !assessment?.action);
    if (data.server) setText(address.querySelector('code'), data.server.host + ':' + data.server.port);
    if (!assessment) return;
    const invalid = own && assessment.invalid_slot === slot;
    const inventory = own && assessment.inventory?.[slot];
    const pending = own && box.dataset.pendingSlot === slot;
    const tracker = assessment.tracker_linked;
    const inventoryLabel = inventory?.current ? t('Inventarstand verfügbar')
      : t('Vollständiger Empfang im Spiel nicht bestätigt');
    let action = recommendations[assessment.action] || '';
    if (invalid) action = t('Der Server hat die Textanmeldung für diesen Slot abgelehnt. Vergleiche Serveradresse und Slotnamen mit dem Host.');
    else if (!action && own && presence.state !== 'connected') {
      action = t('Vergleiche Serveradresse und Slotnamen im Spielclient. Öffne bei Bedarf die Anleitung für dein Spiel.');
    } else if (!action && pending) {
      action = t('Ein Item wurde gefunden. Prüfe die Spielclient-Verbindung und die Synchronisierung in der Spielanleitung.');
    }
    if (box.dataset.archived === '1') action = '';
    const actionText = children(box, '[data-connection-action]');
    actionText.hidden = !action;
    setText(actionText, action);
    children(box, '[data-connection-refresh]').hidden = !tracker || !assessment.tracker_stale;
    const lines = [
      [t('Archipelago-Server'), servers[assessment.server]],
      [t('Hintergrundleser'), window.HUB_UI.consoleStates[assessment.reader] || t('Unbekannt')],
      [t('Tracker'), tracker
        ? !assessment.tracker ? t('Noch keine Daten')
          : assessment.tracker_stale ? t('Veralteter Datenstand') : t('Aktueller Datenstand')
        : t('Kein Raum verknüpft')]
    ];
    if (own) {
      lines.push([t('Slotname'), invalid ? t('Vom Server für die Textanmeldung abgelehnt') : t('Im Seed hinterlegt')]);
      if (assessment.personal_slot === slot) lines.push([t('Persönliche Textkonsole'),
        window.HUB_UI.consoleStates[assessment.personal] || t('Unbekannt')]);
      lines.push([t('Itemempfang'), pending ? t('Gefunden · Empfang unbestätigt') : inventoryLabel]);
      if (inventory) lines.push([t('Letzter Inventarstand'), date(inventory.observed_at)]);
      if (presence.joined_at) lines.push([t('Letzte bestätigte Spielclient-Verbindung'), date(presence.joined_at)]);
      if (presence.parted_at) lines.push([t('Letzte bestätigte Trennung'), date(presence.parted_at)]);
      if (presence.observed_at) lines.push([t('Letzter beobachteter Verbindungsstand'), date(presence.observed_at)]);
      if (assessment.activity?.[slot]) lines.push([t('Letzte beobachtete Spielaktivität'), date(assessment.activity[slot])]);
    }
    if (assessment.tracker) lines.push([t('Letzter erfolgreicher Tracker-Abruf'), date(assessment.tracker)]);
    const facts = children(box, '[data-connection-facts]');
    const version = JSON.stringify(lines);
    if (facts.dataset.version !== version) {
      facts.dataset.version = version;
      facts.replaceChildren(...lines.map(([label, value]) => {
        const row = document.createElement('div');
        const dt = document.createElement('dt');
        const dd = document.createElement('dd');
        dt.textContent = label;
        dd.textContent = value;
        row.append(dt, dd);
        return row;
      }));
    }
  }

  function stale(data) {
    if (!data) return data;
    return {...data, diagnosis: null, slot_status: Object.fromEntries(
      Object.entries(data.slot_status || {}).map(([slot, status]) => [slot, {
        ...status, state: status.state === 'unknown' ? 'unknown' : 'stale'
      }]))};
  }

  window.HUB_CONNECTION = {badge, render, stale};
})();
