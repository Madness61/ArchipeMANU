/* Spoiler-gated item search and personal progression help. */
(() => {
  const root=document.getElementById('progression-panel');
  if(!root)return;
  const t=window.HUB_I18N.t, $=id=>document.getElementById(id);
  const node=(tag,text,cls)=>{const n=document.createElement(tag);if(text!=null)n.textContent=text;if(cls)n.className=cls;return n;};
  const classes={
    progression:t('Progression'),useful:t('Useful'),filler:t('Filler'),trap:t('Trap')
  };
  const checkLabels={
    checked:t('Bereits eingesammelt'), unchecked:t('Noch nicht eingesammelt'), unknown:t('Fundstatus unbekannt')
  };
  const receiptLabels={
    received:t('Empfang bestätigt'), not_received:t('Zu diesem Stand noch nicht empfangen'), unknown:t('Empfang unbekannt')
  };
  const itemStates={
    found:t('Gefunden · Empfang unbestätigt'), unchecked:t('Offen'), unreceived:t('Noch nicht erhalten'),
    received:t('Erhalten'), unknown:t('Status unbekannt')
  };
  const foundPending = copy => copy.state === 'found';
  const disclosures = new Set();
  const reasons={
    busy:t('Archipelago wird gerade verwendet. Bitte die Analyse später erneut starten.'),
    historical_seed:t('Für diesen älteren Seed fehlen die Rekonstruktionsdaten. Die Itemsuche bleibt verfügbar.'),
    placements_missing:t('Für diesen Seed sind keine vollständigen, verifizierten Itemplatzierungen gespeichert.'),
    inventory_missing:t('Ein vollständiger, aktueller Itemzustand fehlt. Nutze /received in der Konsole oder warte auf den verknüpften Tracker.'),
    runtime_changed:t('Die installierte Archipelago- oder APWorld-Version passt nicht zum Seed. Die Itemsuche bleibt verfügbar.'),
    yaml_changed:t('Die ursprünglichen Spieler-YAMLs fehlen oder stimmen nicht mehr mit dem Seed überein.'),
    reconstruction_mismatch:t('Die rekonstruierte Welt stimmt nicht vollständig mit dem erzeugten Seed überein. Es werden keine Logikergebnisse angezeigt.'),
    item_links:t('Item-Link-Gruppen können noch nicht zuverlässig dynamisch ausgewertet werden. Nutze die statische Analyse und Itemsuche.'),
    incomplete_checks:t('Die gemeldeten Checks passen nicht vollständig zur rekonstruierten Welt.'),
    incomplete_start_inventory:t('Das Startinventar ist noch nicht vollständig vom Server bestätigt.'),
    unmatched_synthetic_item:t('Ein zusätzliches Start- oder Serveritem lässt sich nicht eindeutig dem Seed zuordnen.'),
    unmatched_receipt:t('Ein empfangenes Item lässt sich nicht eindeutig dem Seed zuordnen.'),
    timeout:t('Die Berechnung hat ihr Zeitlimit erreicht. Konsole und Itemsuche bleiben verfügbar.'),
    worker_failed:t('Diese Spielwelt konnte nicht zuverlässig ausgewertet werden. Konsole und Itemsuche bleiben verfügbar.')
  };
  let revealed=root.dataset.revealed==='1', view='finder', openRequest=0;
  const scrollPositions = new Map();
  const finderForm = $('progression-search');
  const nextForm = $('progression-analyze');
  const goalForm = $('progression-goal-analyze');
  const live = $('live-progression');
  const liveSlot = $('live-analysis-slot');
  const inlineForm=$('live-item-search');
  const fail=text=>{$('progression-error').textContent=text;$('progression-error').hidden=!text;};
  async function api(path,body,signal){
    const response=await fetch(root.dataset.base+path,{cache:'no-store',signal,...(body?{method:'POST',headers:{'X-CSRF-Token':root.dataset.csrf},body:new URLSearchParams(body)}:{})});
    const data=await response.json();
    if(response.status===401)window.HUB_AUTH_REQUIRED?.(data.login_url);
    if(!response.ok){const error=Error(data.error||t('Die Anfrage konnte nicht abgeschlossen werden.'));error.status=response.status;throw error;}
    return data;
  }
  const cooperation = window.HUB_COOPERATION?.(api, () => revealed, checkView, disclose, reasons);
  function showTab(value){
    view=value;
    root.dataset.view=value;
    $('progression-title').textContent={finder:t('Item-Finder'),next:t('Was bringt mich weiter?'),goal:t('Spielziel')}[value];
    root.querySelectorAll('[data-progression-section]').forEach(n=>n.hidden=n.dataset.progressionSection!==view);
    root.querySelectorAll('[data-progression-tab]').forEach(n=>{if(n.dataset.progressionTab===view)n.setAttribute('aria-current','page');else n.removeAttribute('aria-current');});
  }
  function selectTab(value){
    if (value !== view) scrollPositions.set(view, root.scrollTop);
    stopFinder();
    stopAnalysis();
    fail('');
    showTab(value);
    if (revealed && root.open) {
      if (view === 'finder') find();
      else activateAnalysis();
      root.scrollTop = scrollPositions.get(view) || 0;
    }
  }
  function consent(value){
    const changed=revealed!==value;
    revealed=value;$('progression-consent').hidden=value;$('progression-content').hidden=!value;
    $('progression-hide').hidden = !value;
    if($('live-item-consent'))$('live-item-consent').hidden=value||!$('live-item-query').value.trim()||root.open;
    if(!value&&$('live-item-output')){$('live-item-output').hidden=true;$('live-item-results').replaceChildren();}
    if(!value){
      inlineSequence++;
      inlineBusy = false;
      disclosures.clear();
      stopFinder();
      resetFinderResults();
      stopAnalysis();
      clearAnalysis();
      clearGoal();
      scrollPositions.clear();
    }
    if (live) {
      live.querySelector('[data-live-locked]').hidden = value;
      live.querySelector('[data-live-analysis]').hidden = !value;
      syncLive();
    }
    if(changed) {
      cooperation?.consent(value);
      document.dispatchEvent(new Event('hub:progression-consent'));
    }
  }
  async function open(value){
    if($('live-item-consent'))$('live-item-consent').hidden=true;
    fail('');
    const current = ++openRequest;
    showTab(value);
    $('progression-content').hidden = true;
    $('progression-consent').hidden = true;
    $('progression-hide').hidden = true;
    stopAnalysis();
    if(!root.open)root.showModal();
    try {
      const state=await api('/state?consent_only=1');
      if (current !== openRequest || !root.open) return;
      consent(state.revealed);
      selectTab(value);
      if (!state.revealed) $('progression-reveal').focus();
      else if (value === 'finder') finderForm.elements.q.focus({preventScroll:true});
    } catch(error) {
      if (current === openRequest && root.open) {
        consent(false);
        fail(error.message);
      }
    }
  }
  document.querySelectorAll('[data-progression-open]').forEach(button=>button.addEventListener('click',()=>{
    if(button.hasAttribute('data-round-analysis')){
      for(const form of [nextForm, goalForm]){
        const select=form?.elements.slot;
        const selected=$('round-player-detail').dataset.slot;
        if(select?.options && [...select.options].some(option=>option.value===selected)) select.value=selected;
      }
    }
    if (button.dataset.progressionOpen === 'finder') {
      prefillFinder(button.dataset.itemSearch || $('live-item-query')?.value);
    }
    open(button.dataset.progressionOpen);
  }));
  root.querySelectorAll('[data-progression-tab]').forEach(button=>button.addEventListener('click',()=>selectTab(button.dataset.progressionTab)));
  $('progression-close').addEventListener('click',()=>root.close());
  root.addEventListener('close',()=>{
    if (root.open) return;
    openRequest++;
    stopFinder();
    stopAnalysis();
    consent(revealed);
  });
  for (const [id, reveal] of [['progression-reveal', '1'], ['progression-hide', '0']]) {
    const button = $(id);
    button.addEventListener('click', async () => {
      button.disabled = true;
      if (reveal === '0') stopAnalysis();
      try {
        const state = await api('/consent', {reveal});
        consent(state.revealed);
        if (root.open) {
          selectTab(view);
          const focus = state.revealed ? view === 'finder' ? finderForm.elements.q
            : root.querySelector('[data-progression-tab][aria-current]') : $('progression-reveal');
          focus.focus({preventScroll:true});
        }
      } catch(error) {
        if (root.open && revealed) selectTab(view);
        fail(error.message);
      } finally {
        button.disabled = false;
      }
    });
  }
  function observation(at){return at?new Date(at*1000).toLocaleString(window.HUB_I18N.locale):t('Unbekannter Status');}
  function playerLabel(name, text=name, tag='span'){
    const label = node(tag, text, 'progression-player');
    label.dataset.playerName = name;
    label.style.setProperty('--player', window.HUB_UI.playerColor(name));
    return label;
  }
  function statusLabel(state){
    const label = node('span', null, 'progression-item-status ' + state);
    const symbol = node('span', {received:'✓', found:'◐', unchecked:'○', unreceived:'○', unknown:'?'}[state]);
    symbol.setAttribute('aria-hidden', 'true');
    label.append(symbol, itemStates[state]);
    return label;
  }
  function copyDetails(row){
    return [
      [t('Fundstatus'), checkLabels[row.check_status]],
      [t('Empfangsstatus'), receiptLabels[row.receipt_status]],
      [t('Check-Stand'), observation(row.check_at)],
      [t('Empfangsstand'), observation(row.receipt_at)]
    ];
  }
  function placementFinder(row) {
    const {name, game} = row.finder_player;
    return playerLabel(name, name + ' · ' + game);
  }
  function disclose(details, render) {
    const update = () => {
      if (details.open && details.children.length === 1) details.append(render());
      else if (!details.open && details.children.length > 1) details.lastElementChild.remove();
    };
    details.addEventListener('toggle', update);
    update();
  }
  // Compact live search reuses the same evidence, consent and endpoint as the
  // detailed finder. No progression worker is created by searching.
  let inlinePage=1,inlineSequence=0,inlineTimer=null,inlineEvidence='',inlineBusy=false;
  const inlineFail=text=>{if($('live-item-error')){$('live-item-error').textContent=text;$('live-item-error').hidden=!text;}};
  async function inlineFind(){
    if(!inlineForm)return;
    const query=$('live-item-query').value.trim(),current=++inlineSequence;
    if(!query){$('live-item-output').hidden=true;$('live-item-results').replaceChildren();return;}
    inlineFail('');
    if(!revealed){consent(false);return;}
    inlineBusy=true;
    try{
      const data=await api('/items?'+new URLSearchParams({q:query,page:inlinePage,limit:5}));
      if(current!==inlineSequence||!revealed)return;
      inlinePage=data.page;
      const results = $('live-item-results');
      const expanded = new Set([...results.querySelectorAll('details[open]')].map(detail => detail.dataset.placement));
      results.replaceChildren(...data.rows.map(row=>{
        const card=node('article',null,'live-item-result');
        const heading=node('div',null,'row spread');
        heading.append(node('h4',row.item),statusLabel(row.state));
        const details = node('details');
        details.dataset.placement = row.id;
        details.open = expanded.has(String(row.id));
        details.append(node('summary', t('Fundort')));
        disclose(details, () => {
          const content = node('div', null, 'small');
          content.append(node('p'), node('p', row.location));
          content.firstElementChild.append(placementFinder(row));
          return content;
        });
        const recipient = node('p', t('Empfänger') + ' · ', 'small');
        recipient.append(playerLabel(row.recipient_player.name));
        card.append(heading, recipient, details);
        return card;
      }));
      $('live-item-output').hidden=false;
      $('live-item-count').textContent=data.available?t('{v0} Treffer',{v0:data.total.toLocaleString(window.HUB_I18N.locale)}):reasons.placements_missing;
      $('live-item-previous').hidden=$('live-item-next').hidden=data.pages<=1;
      $('live-item-previous').disabled=inlinePage<=1;$('live-item-next').disabled=inlinePage>=(data.pages||1);
    }catch(error){if(current===inlineSequence){if(error.status===403)consent(false);inlineFail(error.message);}}
    finally{if(current===inlineSequence)inlineBusy=false;}
  }
  if(inlineForm){
    const linkedItem = new URLSearchParams(location.search).get('item_search');
    if (linkedItem) {
      $('live-item-query').value = linkedItem.slice(0, 100);
      requestAnimationFrame(() => inlineForm.requestSubmit());
    }

    inlineForm.addEventListener('submit',event=>{event.preventDefault();clearTimeout(inlineTimer);inlinePage=1;inlineFind();});
    $('live-item-query').addEventListener('input',()=>{clearTimeout(inlineTimer);inlineSequence++;inlineBusy=false;inlinePage=1;
      $('live-item-output').hidden=true;
      if(!$('live-item-query').value.trim()){$('live-item-results').replaceChildren();$('live-item-consent').hidden=true;inlineFail('');}
      else if(revealed)inlineTimer=setTimeout(inlineFind,350);
    });
    $('live-item-reveal').addEventListener('click',async()=>{try{const state=await api('/consent',{reveal:'1'});consent(state.revealed);inlinePage=1;inlineFind();}catch(error){inlineFail(error.message);}});
    $('live-item-hide').addEventListener('click',async()=>{try{await api('/consent',{reveal:'0'});inlineSequence++;consent(false);}catch(error){inlineFail(error.message);}});
    $('live-item-previous').addEventListener('click',()=>{inlinePage--;inlineFind();});
    $('live-item-next').addEventListener('click',()=>{inlinePage++;inlineFind();});
    document.addEventListener('hub:console-state',event=>{
      const evidence=JSON.stringify([event.detail.recording?.last_event,event.detail.webhost?.last_success]);
      if(evidence===inlineEvidence)return;inlineEvidence=evidence;
      if(revealed&&!inlineBusy&&$('live-item-query').value.trim())inlineFind();
    });
  }
  const playerForm = $('round-item-filters');
  if (playerForm) {
    const panel = $('round-player-items');
    const sheet = $('round-player-detail');
    const tools = $('round-item-tools');
    const views = [...panel.querySelectorAll('[data-round-item-view]')];
    const unknown = panel.querySelector('[data-round-item-view="unknown"]');
    const worlds = [...tools.querySelectorAll('[data-round-item-world]')];
    const results = $('round-item-list');
    const message = $('round-item-result-status');
    const spoiler = $('round-item-spoilers');
    const pagination = $('round-item-pagination');
    const previous = $('round-item-previous');
    const next = $('round-item-next');
    const {locale} = window.HUB_I18N;
    const number = new Intl.NumberFormat(locale);
    const pageSize = 10;
    const players = new Map([...document.querySelectorAll('[data-round-player]')].map(choice => [choice.dataset.roundPlayer, choice.id]));
    const empty = {
      open: t('Keine offenen Progression-Items bestätigt.'),
      received: t('Noch kein Empfang eines Progression-Items bestätigt.'),
      unknown: t('Keine Progression-Items mit unbekanntem Status.')
    };
    let focus = 'open', world = 'all', playerPage = 1, chooseInitialView = true, version = '', itemKey = '', queryTimer;
    let itemRequest = 0, moveToResults = false;
    const visible = () => !panel.closest('[data-round-panel]').hidden && !document.hidden;

    function itemRow(group, expanded) {
      const row = node('li', null, 'round-item');
      row.dataset.item = JSON.stringify([group.recipient, group.name]);
      row.dataset.state = ['found', 'unreceived', 'unchecked', 'unknown', 'received'].find(state => group.states[state]) || 'unknown';
      const heading = node('div', null, 'round-item-main');
      heading.append(node('strong', group.name + (group.total > 1 ? ' × ' + number.format(group.total) : '')));
      const counts = node('div', null, 'row round-item-counts');
      for (const [state, label] of Object.entries(itemStates)) {
        const count = group.states[state];
        if (count) counts.append(node('span', group.total > 1 ? number.format(count) + ' · ' + label : label, state));
      }
      heading.append(counts);
      row.append(heading);
      if (world === 'outgoing') {
        const label = t('Für {v0}', {v0: group.recipient});
        const recipient = node('p', null, 'muted round-item-source');
        if (players.has(group.recipient)) {
          const link = playerLabel(group.recipient, label, 'a');
          link.href = '#' + players.get(group.recipient);
          recipient.append(link);
        } else {
          recipient.textContent = label;
        }
        row.append(recipient);
      }
      if (group.copies?.length) {
        const locations = node('details');
        locations.open = expanded;
        locations.append(node('summary', t('Fundorte')));
        disclose(locations, () => {
          const copies = node('ul');
          for (const copy of group.copies) {
            const item = node('li');
            const status = [checkLabels[copy.check_status], receiptLabels[copy.status]];
            const detail = node('small');
            if (world !== 'outgoing' && players.has(copy.finder)) {
              const link = playerLabel(copy.finder, copy.finder + ' · ' + copy.game, 'a');
              link.href = '#' + players.get(copy.finder);
              detail.append(link, ' · ');
            }
            detail.append(status.join(' · '));
            detail.title = copyDetails({...copy, receipt_status:copy.status}).slice(2)
              .map(([label, value]) => label + ' · ' + value).join('\n');
            item.append(node('strong', copy.location), detail);
            if (cooperation) item.append(cooperation.bookmark(copy.finder, copy.location_id), cooperation.taskRequest({
              finder: copy.finder_id, location_id: copy.location_id, item_id: copy.item_id, item: group.name,
            }, group.recipient));
            copies.append(item);
          }
          return copies;
        });
        row.append(locations);
      }
      return row;
    }

    function setFocus(value) {
      focus = value;
      playerPage = 1;
      views.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.roundItemView === value)));
    }

    function setWorld(value) {
      world = value;
      playerPage = 1;
      worlds.forEach(button => button.setAttribute('aria-pressed', String(button.dataset.roundItemWorld === value)));
    }

    function clearItems() {
      moveToResults = false;
      results.replaceChildren();
      unknown.hidden = true;
      pagination.hidden = true;
      message.textContent = t('Progression-Items werden geladen …');
    }
    async function loadPlayerItems() {
      if (!visible() || !sheet.dataset.slot) return;
      const query = playerForm.elements.q.value.trim();
      const params = new URLSearchParams({recipient: sheet.dataset.slot, focus, world, q: query, page: playerPage, limit: pageSize});
      const key = JSON.stringify([params.toString(), revealed, version]);
      if (key === itemKey) return;
      itemKey = key;
      const request = ++itemRequest;
      try {
        const data = await api('/items?' + params);
        if (request !== itemRequest) return;
        if (revealed !== data.revealed) {
          consent(data.revealed);
          return;
        }
        document.dispatchEvent(new CustomEvent('hub:item-receipt', {
          detail: {slot: sheet.dataset.slot, pending: data.pending}
        }));
        if (chooseInitialView) {
          chooseInitialView = false;
          const initial = ['open', 'unknown', 'received'].find(value => data.counts[value] > 0);
          if (initial && initial !== focus) {
            setFocus(initial);
            loadPlayerItems();
            return;
          }
        }
        const expanded = new Set([...results.querySelectorAll('details[open]')].map(detail => detail.closest('li').dataset.item));
        const focused = document.activeElement.closest?.('.round-item')?.dataset.item;
        results.replaceChildren(...data.rows.map(group => itemRow(group, expanded.has(JSON.stringify([group.recipient, group.name])))));
        if (focused) [...results.children].find(row => row.dataset.item === focused)?.querySelector('summary')?.focus({preventScroll:true});
        for (const button of views) {
          const count = data.counts[button.dataset.roundItemView];
          button.firstElementChild.textContent = count ? number.format(count) : '';
          if (button === unknown) button.hidden = !count && focus !== 'unknown';
        }
        playerPage = data.page;
        const hasItems = Object.values(data.counts).some(Boolean);
        message.textContent = !data.available ? reasons.placements_missing : data.total ? ''
          : query || world !== 'all' ? t('Keine passenden Progression-Items.')
          : !hasItems ? t('Keine Progression-Items für diesen Slot gespeichert.') : empty[focus];
        tools.hidden = !data.available || (!revealed && !hasItems && !query);
        $('round-item-worlds').hidden = !revealed;
        playerForm.hidden = !query && data.total <= pageSize;
        spoiler.hidden = !data.available;
        spoiler.textContent = revealed ? t('Fundorte ausblenden') : t('Fundorte zeigen (Spoiler)');
        pagination.hidden = data.pages <= 1;
        previous.disabled = playerPage <= 1;
        next.disabled = playerPage >= data.pages;
        $('round-item-page').textContent = t('Seite {v0} von {v1}', {v0: number.format(playerPage), v1: number.format(data.pages)});
        if (moveToResults) {
          moveToResults = false;
          results.focus({preventScroll: true});
          results.scrollIntoView({block: 'start'});
        }
      } catch (error) {
        if (request !== itemRequest) return;
        if (error.status === 403 || error.status === 401) {
          clearItems();
          tools.hidden = spoiler.hidden = true;
        }
        message.textContent = error.message;
        itemKey = '';
      }
    }

    function search() {
      clearTimeout(queryTimer);
      playerPage = 1;
      chooseInitialView = false;
      loadPlayerItems();
    }

    playerForm.addEventListener('submit', event => { event.preventDefault(); search(); });
    playerForm.elements.q.addEventListener('input', () => {
      clearTimeout(queryTimer);
      queryTimer = setTimeout(search, 180);
    });
    for (const button of views) button.addEventListener('click', () => {
      if (focus === button.dataset.roundItemView) return;
      chooseInitialView = false;
      setFocus(button.dataset.roundItemView);
      clearItems();
      loadPlayerItems();
    });
    for (const button of worlds) button.addEventListener('click', () => {
      chooseInitialView = false;
      setWorld(world === button.dataset.roundItemWorld ? 'all' : button.dataset.roundItemWorld);
      clearItems();
      loadPlayerItems();
    });
    spoiler.addEventListener('click', async () => {
      spoiler.disabled = true;
      try {
        const state = await api('/consent', {reveal: revealed ? '0' : '1'});
        consent(state.revealed);
      } catch (error) { message.textContent = error.message; }
      finally { spoiler.disabled = false; }
    });
    function turnPage(offset) {
      playerPage += offset;
      moveToResults = true;
      loadPlayerItems();
    }
    previous.addEventListener('click', () => turnPage(-1));
    next.addEventListener('click', () => turnPage(1));
    document.addEventListener('hub:round-player', () => {
      clearTimeout(queryTimer);
      playerForm.reset();
      chooseInitialView = true;
      setFocus('open');
      setWorld('all');
      itemKey = '';
      itemRequest++;
      clearItems();
      tools.hidden = spoiler.hidden = true;
      loadPlayerItems();
    });
    document.addEventListener('hub:round-players-visible', loadPlayerItems);
    document.addEventListener('hub:progression-consent', () => {
      if (!revealed) {
        setWorld('all');
        clearItems();
        $('round-item-worlds').hidden = true;
        spoiler.textContent = t('Fundorte zeigen (Spoiler)');
      }
      itemKey = '';
      itemRequest++;
      loadPlayerItems();
    });
    document.addEventListener('hub:round-data', event => {
      const updated = JSON.stringify(event.detail);
      if (updated !== version) {
        version = updated;
        loadPlayerItems();
      }
    });
    document.addEventListener('visibilitychange', () => {
      if (!visible()) return;
      loadPlayerItems();
    });
    loadPlayerItems();
  }

  const finderResults = $('progression-results');
  const finderRows = $('progression-rows');
  const quickFilters = [...finderForm.querySelectorAll('[data-finder-filter]')];
  const finderIsActive = () => revealed && root.open && view === 'finder';
  let finderPage = 1, finderTimer, finderRequest, finderKey, finderRowsKey;

  function syncQuickFilters() {
    for (const button of quickFilters) {
      button.setAttribute('aria-pressed', String(finderForm.elements[button.dataset.finderFilter].value === button.dataset.value));
    }
  }

  function stopFinder() {
    clearTimeout(finderTimer);
    finderRequest?.abort();
    finderRequest = null;
    finderResults.removeAttribute('aria-busy');
  }

  function resetFinderResults() {
    finderKey = finderRowsKey = null;
    finderRows.replaceChildren();
    finderResults.hidden = $('progression-pagination').hidden = true;
    $('progression-count').textContent = '';
  }

  function prefillFinder(query) {
    if (!query?.trim() || finderForm.elements.q.value === query.trim().slice(0, 100)) return;
    finderForm.reset();
    finderForm.elements.q.value = query.trim().slice(0, 100);
    finderPage = 1;
    syncQuickFilters();
  }

  function finderPlacement(row, expanded) {
    const placement = node('tr', null, 'progression-placement');
    const details = node('tr', null, 'progression-placement-details');
    const detailCell = details.insertCell();
    placement.setAttribute('role', 'row');
    details.setAttribute('role', 'row');
    detailCell.setAttribute('role', 'cell');
    detailCell.colSpan = 4;
    details.id = 'finder-placement-' + row.id;
    const button = node('button', null, 'progression-item-toggle');
    button.append(node('span', row.item));
    button.type = 'button';
    button.dataset.placement = row.id;
    button.setAttribute('aria-controls', details.id);
    function toggle(open) {
      details.hidden = !open;
      button.setAttribute('aria-expanded', String(open));
      if (!open) {
        detailCell.replaceChildren();
        return;
      }
      const values = node('dl');
      for (const [label, value] of [
        [t('Finder / Welt'), placementFinder(row)],
        [t('Fundort'), row.location],
        [t('Empfänger'), row.recipient_player.name + ' · ' + row.recipient_player.game],
        ...copyDetails(row)
      ]) {
        const field = node('div');
        const description = node('dd');
        description.append(value);
        field.append(node('dt', label), description);
        values.append(field);
      }
      detailCell.append(values);
      if (cooperation) detailCell.append(cooperation.bookmark(row.finder_player.name, row.location_id),
        cooperation.taskRequest(row, row.recipient_player.name));
    }
    toggle(expanded);
    button.addEventListener('click', () => toggle(details.hidden));
    for (const [key, value] of [
      ['item', button], ['class', node('span', classes[row.category] || row.category, 'progression-class ' + row.category)],
      ['recipient', playerLabel(row.recipient_player.name)], ['status', statusLabel(row.state)]
    ]) {
      const cell = placement.insertCell();
      cell.setAttribute('role', 'cell');
      cell.dataset.field = key;
      cell.append(value);
    }
    return [placement, details];
  }

  async function find(moveToResults = false) {
    if (!finderIsActive()) return;
    stopFinder();
    fail('');
    const {q, location: locationQuery, recipient, finder_player, category, status, receipt} = finderForm.elements;
    const params = new URLSearchParams({
      q: q.value.trim(), location: locationQuery.value.trim(), owner: recipient.value === 'mine' ? 'mine' : 'all', finder_player: finder_player.value,
      recipient_player: recipient.value.startsWith('slot:') ? recipient.value.slice(5) : '',
      category: category.value, status: status.value, receipt: receipt.value, page: finderPage
    });
    const key = params.toString();
    const request = new AbortController();
    finderRequest = request;
    finderResults.setAttribute('aria-busy', 'true');
    if (key !== finderKey) $('progression-count').textContent = t('Items werden gesucht …');
    try {
      const data = await api('/items?' + params, null, request.signal);
      if (finderRequest !== request || !finderIsActive()) return;
      finderPage = data.page;
      const rowsKey = JSON.stringify(data.rows);
      if (rowsKey !== finderRowsKey) {
        const expanded = new Set([...finderRows.querySelectorAll('button[aria-expanded="true"]')].map(button => button.dataset.placement));
        const focused = document.activeElement.dataset.placement;
        const scroll = finderResults.scrollTop;
        finderRows.replaceChildren(...data.rows.flatMap(row => finderPlacement(row, expanded.has(String(row.id)))));
        finderResults.scrollTop = key === finderKey ? scroll : 0;
        if (focused != null) finderRows.querySelector(`[data-placement="${focused}"]`)?.focus({preventScroll: true});
        finderRowsKey = rowsKey;
      }
      params.set('page', finderPage);
      finderKey = params.toString();
      finderResults.hidden = !data.rows.length;
      $('progression-count').textContent = !data.available ? reasons.placements_missing : data.total
        ? t('{v0} passende Items', {v0:number(data.total)}) : t('Keine passenden Items.');
      $('progression-pagination').hidden = data.pages <= 1;
      $('progression-page').textContent = t('Seite {v0} von {v1}', {v0:number(finderPage), v1:number(data.pages)});
      $('progression-previous').disabled = finderPage <= 1;
      $('progression-next').disabled = finderPage >= data.pages;
      if (moveToResults && !finderResults.hidden) finderResults.focus({preventScroll: true});
    } catch (error) {
      if (finderRequest !== request) return;
      if (error.status === 401 || error.status === 403) consent(false);
      else if (key !== finderKey) resetFinderResults();
      fail(error.message);
    } finally {
      if (finderRequest === request) {
        finderRequest = null;
        finderResults.removeAttribute('aria-busy');
      }
    }
  }

  function searchFinder(delay = 0) {
    stopFinder();
    syncQuickFilters();
    finderPage = 1;
    if (delay) finderTimer = setTimeout(find, delay);
    else find();
  }

  finderForm.addEventListener('submit', event => { event.preventDefault(); searchFinder(); });
  finderForm.addEventListener('change', event => { if (event.target.matches('select')) searchFinder(); });
  for (const field of [finderForm.elements.q, finderForm.elements.location]) {
    field.addEventListener('input', () => searchFinder(220));
  }
  for (const button of quickFilters) button.addEventListener('click', () => {
    const filter = finderForm.elements[button.dataset.finderFilter];
    filter.value = filter.value === button.dataset.value ? filter.options[0].value : button.dataset.value;
    searchFinder();
  });
  $('progression-previous').addEventListener('click', () => { finderPage--; find(true); });
  $('progression-next').addEventListener('click', () => { finderPage++; find(true); });

  const entry = new URLSearchParams(location.search);
  const entryQuery = entry.get('item_search') || entry.get('q');
  if (entryQuery) prefillFinder(entryQuery);
  else if (root.dataset.personal === '1') finderForm.elements.recipient.value = 'mine';
  for (const [parameter, field, prefix] of [['recipient_player', 'recipient', 'slot:'], ['finder_player', 'finder_player', ''], ['category', 'category', '']]) {
    const value = prefix + entry.get(parameter);
    const select = finderForm.elements[field];
    if (entry.has(parameter) && [...select.options].some(option => option.value === value)) select.value = value;
  }
  if (entry.has('location')) finderForm.elements.location.value = entry.get('location').slice(0, 100);
  if (finderForm.elements.finder_player.value || finderForm.elements.location.value) {
    finderForm.querySelector('.progression-filter-details').open = true;
  }
  syncQuickFilters();
  if (entry.get('finder') === '1' && $('seed-finder')) {
    const page = Number(entry.get('page'));
    if (Number.isSafeInteger(page) && page > 1) finderPage = page;
    requestAnimationFrame(() => open('finder'));
  }
  const placementRank = copy => {
    if (copy.receipt_status==='received') return 4;
    if (copy.check_status==='unchecked') return 0;
    if (foundPending(copy)) return copy.receipt_status==='not_received'?1:2;
    return 3;
  };
  const number = value => value.toLocaleString(window.HUB_I18N.locale);
  function hintDisclosure(key, label, content) {
    const details = node('details', null, 'progression-hint-stage');
    details.open = disclosures.has(key);
    details.append(node('summary', label));
    details.addEventListener('toggle', () => {
      if (!details.isConnected) return;
      if (details.open) disclosures.add(key);
      else disclosures.delete(key);
    });
    disclose(details, content);
    return details;
  }

  function recommendation(row, targets, expanded, pending=false){
    const item=row.items[0];
    const box=node('details',null,'progression-recommendation');
    box.dataset.item=item.name;
    box.open=expanded.has(item.name);
    const copies=[...(item.placements||[])].sort((a,b)=>placementRank(a)-placementRank(b));
    const main=pending?copies.find(foundPending):copies[0];
    const checks=row.new_checks.length, regions=row.new_regions.length;
    const gain=checks ? (checks===1?t('+1 Check'):t('+{v0} Checks',{v0:number(checks)}))
      : regions ? (regions===1?t('+1 Bereich'):t('+{v0} Bereiche',{v0:number(regions)})) : '';
    const summary=node('summary');
    const title=node('span',null,'progression-recommendation-title');
    title.append(node('strong',item.name));
    if(gain)title.append(node('span',gain,'progression-gain'));
    summary.append(title);
    if (main && main.state !== 'unchecked') summary.append(statusLabel(main.state));
    box.append(summary);
    disclose(box, () => {
      const details = node('div', null, 'progression-recommendation-body');
      const key = JSON.stringify([analyzedSlot, item.name]);
      const copyKeys = copies.map(copy => JSON.stringify([key, copy.finder, copy.location_id]));
      const buildDetails = () => {
        details.replaceChildren();
        details.append(hintDisclosure(key, t('Neu erreichbare Checks anzeigen'), () => {
          const gainDetails = node('div');
          if (row.new_checks.length) {
            const list = node('div');
            checkView(list)(row.new_checks.map(id => targets.get(id) || {id, name: String(id)}), checkListItem);
            gainDetails.append(node('strong', t('Neue Checks')), list);
          }
          if (row.new_regions.length) {
            const list = node('ul');
            row.new_regions.forEach(region => list.append(node('li', region)));
            gainDetails.append(node('strong', t('Neue Bereiche')), list);
          }
          return gainDetails;
        }));
        if (copies.length) {
          if (copies.length > 1) details.append(node('strong', t('Exemplare und Fundorte')));
          const list = node('ul', null, 'progression-copy-list');
          copies.forEach((copy, index) => {
            const detail = node('li');
            const copyKey = copyKeys[index];
            const fields = copyDetails(copy);
            if (copies.length > 1) detail.append(node('strong', t('Exemplar {v0}', {v0: number(index + 1)})));
            detail.append(node('span', fields.slice(0, 2).map(([,value]) => value).join(' · '), foundPending(copy) ? 'warn' : ''));
            detail.append(hintDisclosure(copyKey, t('Fundwelt aufdecken'), () => {
              const world = node('div', null, 'progression-hint-world');
              world.append(placementFinder(copy), hintDisclosure(copyKey + ':location', t('Konkreten Fundort aufdecken'), () =>
                node('p', copy.location, 'progression-location')));
              return world;
            }));
            if (cooperation && copy.receipt_status !== 'received') detail.append(cooperation.taskRequest(copy, analyzedSlot));
            list.append(detail);
          });
          details.append(list);
        } else {
          details.append(node('p', t('Kein verifizierter Fundort verfügbar.'), 'muted'));
        }
        const hide = node('button', t('Hinweise wieder verbergen'), 'linkish small');
        hide.type = 'button';
        hide.addEventListener('click', () => {
          disclosures.delete(key);
          copyKeys.forEach(copyKey => { disclosures.delete(copyKey); disclosures.delete(copyKey + ':location'); });
          buildDetails();
          details.querySelector('summary')?.focus();
        });
        details.append(hide);
      };
      buildDetails();
      return details;
    });
    return box;
  }
  let analyzedSlot, analysisRevision, resultsKey, spheresKey, shownInventory;
  let reachableChecks = [];

  function checkListItem(location) {
    const item = node('li', location.region ? location.name + ' · ' + location.region : location.name);
    if (cooperation) item.append(cooperation.bookmark(analyzedSlot, location.id));
    return item;
  }

  function checkView(container, className = '') {
    const label = node('label', t('Ansicht'), 'small check-view-control');
    const select = node('select');
    select.append(new Option(t('Liste'), 'list'), new Option(t('Nach Spielgebiet'), 'area'));
    if (container.id === 'live-reachable') select.value = 'area';
    label.append(select);
    const output = node('div', null, 'check-view-results');
    const expanded = new Set();
    let update, context;
    select.addEventListener('change', () => update());

    return (rows, renderRow, {limit = rows.length, empty, scope, more} = {}) => {
      if (context !== scope) expanded.clear();
      context = scope;
      update = () => {
        const grouped = select.value === 'area';
        if (more) more.hidden = grouped || rows.length <= limit;
        if (!rows.length) {
          output.replaceChildren();
          container.replaceChildren(...(empty ? [node('p', empty, 'small muted')] : []));
          return;
        }
        if (label.parentNode !== container) container.replaceChildren(label, output);
        const list = entries => {
          const result = node('ul', null, className);
          result.append(...entries.map(renderRow));
          return result;
        };
        if (!grouped) {
          output.replaceChildren(list(rows.slice(0, limit)));
          return;
        }
        const regions = new Map();
        for (const row of rows) {
          const region = row.region || null;
          if (!regions.has(region)) regions.set(region, []);
          regions.get(region).push(row);
        }
        output.replaceChildren(...[...regions].sort(([a], [b]) =>
          a && b ? a.localeCompare(b, window.HUB_I18N.locale) : Number(!a) - Number(!b)
        ).map(([region, entries]) => {
          const area = node('details', null, 'check-view-area');
          area.open = expanded.has(region);
          area.append(node('summary', [region || t('Spielgebiet unbekannt'), number(entries.length)].join(' · ')));
          disclose(area, () => list(entries));
          area.addEventListener('toggle', () => {
            if (!area.isConnected) return;
            if (area.open) expanded.add(region);
            else expanded.delete(region);
          });
          return area;
        }));
      };
      update();
    };
  }

  const liveChecks = live && checkView($('live-reachable'));
  const reachableView = checkView($('progression-reachable'));
  function renderReachableList() {
    const list = $('progression-reachable');
    if (!$('progression-reachable-details').open || !revealed) {
      list.replaceChildren();
      return;
    }
    reachableView(reachableChecks, checkListItem, {scope: analyzedSlot, empty: t('Keine offenen Checks erreichbar.')});
  }

  $('progression-reachable-details').addEventListener('toggle', renderReachableList);

  function clearRecommendations() {
    resultsKey = shownInventory = null;
    reachableChecks = [];
    reachableView([], null);
    liveChecks?.([], null);
    if (live) $('live-reachable-count').textContent = '';
    for (const id of ['progression-pending-items', 'progression-helpful', 'progression-reachable', 'progression-reachable-count']) $(id).replaceChildren();
    $('progression-pending').hidden = $('progression-reachable-details').hidden = true;
  }

  function clearAnalysis() {
    analyzedSlot = analysisRevision = spheresKey = null;
    clearRecommendations();
    $('progression-sphere-details').hidden = true;
    $('progression-sphere-details').open = $('progression-reachable-details').open = false;
    $('progression-spheres').replaceChildren();
    $('progression-observed')?.replaceChildren();
    live?.querySelector('[data-live-observed]').replaceChildren();
    setAnalysisMessage('');
  }

  function clearGoal() {
    for (const id of ['progression-goal-name','progression-goals','progression-goal-observed']) $(id).replaceChildren();
    $('progression-goal-status').textContent = t('Zielstatus unbekannt');
  }

  function renderGoal(data) {
    $('progression-goal-name').textContent = data.goal_name ? t('Konfiguriertes Spielziel: {v0}', {v0:data.goal_name})
      : t('Die genaue Zielbeschreibung ist für diesen Seed nicht zuverlässig verfügbar.');
    $('progression-goal-status').textContent = data.goal_reached === true ? t('Ziel erreicht')
      : data.goal_reached === false ? t('Ziel offen') : t('Zielstatus unbekannt');
    $('progression-goal-observed').textContent = data.observed_at ? t('Inventarstand {v0}', {v0:observation(data.observed_at)}) : t('Inventarstand unbekannt');
    const theoretical = data.state === 'ready' && typeof data.goal_reachable === 'boolean'
      ? data.goal_reachable ? t('Theoretisch mit dem gemeldeten Inventar erreichbar') : t('Theoretisch mit dem gemeldeten Inventar noch nicht erreichbar')
      : data.state === 'idle' ? t('Theoretische Erreichbarkeit noch nicht geprüft')
      : data.state === 'loading' ? t('Die Spielregeln werden im Hintergrund geprüft …')
      : reasons[data.reason] || t('Noch nicht zuverlässig bestimmbar');
    const goals = $('progression-goals');
    goals.replaceChildren();
    if (data.goal_stale) goals.append(node('p', t('Dieser Fortschrittsstand ist veraltet.'), 'small muted'));
    goals.append(node('p', theoretical));
  }

  function renderSpheres(data) {
    const key = JSON.stringify(data || null);
    if (key === spheresKey) return;
    spheresKey = key;
    const container = $('progression-spheres');
    const stepStates = new Map([...container.querySelectorAll('details')].map(step => [step.dataset.step, step]));
    const spheres = (data?.spheres || []).filter(step => step.locations.length);
    const scroll = container.scrollTop;
    $('progression-sphere-details').hidden = !spheres.length;
    $('progression-sphere-partial').hidden = Boolean(data?.complete);
    const steps = spheres.map(sphere => {
      const step = node('details', null, 'progression-sphere');
      step.dataset.step = sphere.number;
      const old = stepStates.get(step.dataset.step);
      const previousScroll = old?.querySelector('ul')?.scrollTop || 0;
      step.open = Boolean(old?.open);
      const completed = sphere.locations.filter(location => location.check_status === 'checked').length;
      const title = sphere.unreachable ? t('Theoretisch nicht erreichbar') : t('Schritt {v0}', {v0:number(sphere.number)});
      step.append(node('summary', title + ' · ' + t('{v0} Checks', {v0:number(sphere.locations.length)})
        + (completed ? ' · ' + t('{v0} erledigt', {v0:number(completed)}) : '')));
      step.addEventListener('toggle', () => {
        if (!step.open || step.querySelector('ul')) return;
        const list = node('ul');
        if (sphere.locations.length > 10) list.tabIndex = 0;
        list.append(...sphere.locations.map(location => {
          const item = node('li');
          const status = location.check_status === 'checked' ? t('Erledigt')
            : location.check_status === 'unchecked' ? t('Offen') : t('Status unbekannt');
          item.append(node('span', location.name), node('small', status, location.check_status === 'checked' ? 'ok' : 'muted'));
          if (cooperation) item.append(cooperation.bookmark(analyzedSlot, location.id));
          return item;
        }));
        step.append(list);
        list.scrollTop = previousScroll;
      });
      return step;
    });
    const focused = document.activeElement.closest('.progression-sphere')?.dataset.step;
    container.replaceChildren(...steps);
    container.scrollTop = scroll;
    if (focused) steps.find(step => step.dataset.step === focused)?.firstElementChild.focus({preventScroll:true});
  }

  function renderRecommendations(data) {
    const openChecks = data.reachable || [];
    const targets = new Map((data.targets || []).map(location => [location.id, location]));
    const rows = [], pending = [], seen = new Set();
    for (const row of data.singles || []) {
      const item = row.items[0];
      if (row.items.length !== 1 || item.count !== 1 || seen.has(item.name)) continue;
      seen.add(item.name);
      if (!row.new_checks.length && !row.new_regions.length) continue;
      const copies = item.placements || [];
      if (copies.length && copies.every(copy => copy.receipt_status === 'received')) continue;
      (copies.some(foundPending) ? pending : rows).push(row);
    }
    const key = JSON.stringify([openChecks, [...targets], rows, pending]);
    if (key === resultsKey) return;
    resultsKey = key;
    const expanded = new Set([...root.querySelectorAll('.progression-recommendation[open]')].map(detail => detail.dataset.item));
    const helpful = $('progression-helpful');
    const focused = document.activeElement.closest('.progression-recommendation')?.dataset.item;
    $('progression-reachable-details').hidden = false;
    $('progression-reachable-count').textContent = openChecks.length === 1 ? t('1 erreichbarer Check')
      : t('{v0} erreichbare Checks', {v0:number(openChecks.length)});
    if (live && (!reachableChecks.length || JSON.stringify(reachableChecks) !== JSON.stringify(openChecks))) {
      $('live-reachable-count').textContent = $('progression-reachable-count').textContent;
      liveChecks(openChecks, row => node('li', row.name), {scope: analyzedSlot});
    }
    reachableChecks = openChecks;
    renderReachableList();
    $('progression-pending').hidden = !pending.length;
    $('progression-pending-items').replaceChildren(...recommendationList(pending, targets, expanded, $('progression-pending-items'), true));
    const section = node('section', null, 'progression-recommendations');
    section.dataset.recommendationKind = 'singles';
    section.append(node('h3', t('Hilfreiche Items')), ...recommendationList(rows, targets, expanded, helpful));
    if (!rows.length && !pending.length) section.append(node('p', t('Unter den geprüften Items öffnet keines sofort neue Checks oder Bereiche.'), 'muted small'));
    helpful.replaceChildren(...(rows.length || !pending.length ? [section] : []));
    if (focused) [...root.querySelectorAll('.progression-recommendation')].find(detail => detail.dataset.item === focused)?.firstElementChild.focus({preventScroll:true});
  }

  function recommendationList(rows, targets, expanded, container, pending = false) {
    const limit = 5;
    const items = rows.slice(0, limit).map(row => recommendation(row, targets, expanded, pending));
    if (rows.length > limit) {
      const more = node('details', null, 'progression-more');
      more.open = Boolean(container.querySelector('.progression-more[open]'));
      more.append(node('summary', t('Mehr anzeigen') + ' (' + number(rows.length - limit) + ')'),
        ...rows.slice(limit).map(row => recommendation(row, targets, expanded, pending)));
      items.push(more);
    }
    return items;
  }

  function setAnalysisMessage(text, warn = false) {
    const status = $('progression-analysis-state');
    if (status.textContent !== text) status.textContent = text;
    if (live) {
      live.querySelector('[data-live-state]').textContent = text;
      live.querySelector('[data-live-state]').classList.toggle('warn', warn);
    }
    status.hidden = !text;
    status.classList.toggle('warn', warn);
  }

  function renderItems(data, busyExhausted = false) {
    const updating = ['idle', 'loading', 'waiting'].includes(data.state);
    const busy = data.state === 'busy' || data.reason === 'busy' || busyExhausted;
    const ready = data.state === 'ready';
    const scroll = root.scrollTop;
    if (!data.unchanged) {
      renderSpheres(data.static);
      if (ready) renderRecommendations(data);
    }
    if (ready) shownInventory = data.observed_at;
    else if (!updating && !busy && !['inventory_missing', 'worker_failed', 'timeout'].includes(data.reason)) clearRecommendations();
    const observed = ready || !resultsKey ? data.observed_at : shownInventory;
    const stale = Boolean(data.inventory_stale || (resultsKey && !ready));
    const inventory = observed ? t('Inventarstand {v0}', {v0:observation(observed)}) : t('Inventarstand unbekannt');
    const text = stale ? t('Älterer Stand · {v0}', {v0:inventory}) : inventory;
    if ($('progression-observed').textContent !== text) $('progression-observed').textContent = text;
    if (live) live.querySelector('[data-live-observed]').textContent = text;
    const warning = updating && !busy ? t('Berechnung läuft …')
      : busy ? busyExhausted ? t('Analyse ausgelastet. Bitte erneut versuchen.') : t('Die Analyse ist ausgelastet. Bitte kurz warten.')
      : data.inventory_stale ? t('Der Inventarstand ist veraltet.')
      : ready ? data.singles_complete ? '' : t('Die Analyse ist unvollständig.')
      : data.reason === 'inventory_missing' ? reasons.inventory_missing
      : data.reason === 'historical_seed' ? t('Für diesen älteren Seed ist keine Analyse verfügbar.')
      : ['timeout', 'worker_failed'].includes(data.reason) ? t('Die Berechnung ist fehlgeschlagen.')
      : reasons[data.reason] || t('Die Analyse wird für diesen Seed oder Spielstand nicht unterstützt.');
    setAnalysisMessage(warning, !updating || busy);
    const actions = $('progression-diagnostic-actions');
    const connection = actions.querySelector('[data-analysis-connection]');
    const version = actions.querySelector('[data-analysis-version]');
    const world = actions.querySelector('[data-analysis-world-version]');
    connection.hidden = !['inventory_missing', 'incomplete_start_inventory', 'incomplete_checks'].includes(data.reason);
    version.hidden = data.reason !== 'runtime_changed';
    world.hidden = !data.world_version?.expected || !data.world_version?.active;
    if (!world.hidden) world.textContent = t('Benötigt') + ' ' + data.world_version.expected
      + ' · ' + t('Aktiv') + ' ' + data.world_version.active;
    actions.hidden = connection.hidden && version.hidden;
    root.scrollTop = scroll;
  }

  const watchInterval = 15000;
  const busyBackoffs = [4000, 9000, 18000];
  let activeAnalysis;

  function stopAnalysis() {
    if (!activeAnalysis) return;
    clearTimeout(activeAnalysis.timer);
    activeAnalysis.controller?.abort();
    activeAnalysis.button.disabled = false;
    activeAnalysis = null;
  }

  function liveVisible() {
    return live && !root.open && !live.closest('[data-round-panel]')?.hidden && !document.hidden;
  }

  function syncLive() {
    if (!live || root.open) return;
    if (!revealed || !liveVisible()) {
      if (activeAnalysis?.live) stopAnalysis();
    } else if (!activeAnalysis) activateAnalysis(true);
  }

  function activateAnalysis(inLive = false) {
    const mode = !inLive && view === 'goal' ? 'goal' : 'items';
    const form = mode === 'goal' ? goalForm : nextForm;
    if (!form) return;
    const slot = form.elements.slot.value;
    if (mode === 'goal') clearGoal();
    else if (analyzedSlot !== slot) {
      clearAnalysis();
      analyzedSlot = slot;
    }
    if (mode === 'items' && !resultsKey) setAnalysisMessage(t('Inventarstand wird geprüft …'));
    if (liveSlot && mode === 'items') liveSlot.value = slot;
    activeAnalysis = {live: inLive, mode, slot, button:form.querySelector('button'), busyTries:0};
    if (inLive && resultsKey && completedEvidence === personalEvidence.get(slot)) activeAnalysis.watching = true;
    else updateAnalysis(activeAnalysis);
  }

  function analysisIsActive(context) {
    return activeAnalysis === context && (context.live ? liveVisible() : root.open) && revealed;
  }

  function scheduleAnalysis(context, delay, action = 'read', watching = false) {
    clearTimeout(context.timer);
    context.watching = watching;
    context.timer = setTimeout(() => updateAnalysis(context, action), delay);
  }

  async function updateAnalysis(context, action = 'read') {
    if (!analysisIsActive(context) || context.controller) return;
    if (document.hidden && action !== 'manual') {
      scheduleAnalysis(context, watchInterval, action, context.watching);
      return;
    }
    clearTimeout(context.timer);
    context.watching = false;
    const {mode, slot, button} = context;
    const settings = {slot, mode};
    const items = mode === 'items';
    if (items && action !== 'manual') settings.automatic = '1';
    if (items && analysisRevision) settings.known = analysisRevision;
    const evidence = personalEvidence.get(slot);
    const request = new AbortController();
    context.controller = request;
    button.disabled = true;
    fail('');
    try {
      const data = await api('/analysis?' + new URLSearchParams(settings),
        action === 'read' ? null : {slot, mode, ...(action === 'auto' ? {automatic:'1'} : {})}, request.signal);
      if (!analysisIsActive(context) || (data.slot && data.slot !== slot)) return;
      if (!items) {
        renderGoal(data);
        if (data.state === 'loading') scheduleAnalysis(context, 2500);
        return;
      }
      completedEvidence = data.state === 'ready' ? evidence : null;
      analysisRevision = data.revision;
      if (data.signature !== context.signature || action === 'manual') {
        context.signature = data.signature;
        context.busyTries = 0;
      }
      const busy = data.state === 'busy' || data.reason === 'busy';
      if (busy && action !== 'read') context.busyTries++;
      const exhausted = context.busyTries > busyBackoffs.length;
      renderItems(data, exhausted && (busy || data.state === 'idle'));
      if (data.state === 'loading' || data.state === 'waiting') scheduleAnalysis(context, 2500);
      else if (busy && !exhausted) {
        const delay = busyBackoffs[Math.max(0, context.busyTries - 1)];
        scheduleAnalysis(context, data.reason === 'busy' ? Math.max(16000, delay) : delay, 'auto');
      } else if (data.state === 'idle' && !exhausted) scheduleAnalysis(context, 350, 'auto');
      else if (data.state !== 'unsupported' || data.reason === 'inventory_missing' || busy) {
        if (context.live) context.watching = true;
        else scheduleAnalysis(context, watchInterval, 'read', true);
      } else {
        // A failed job stays cached. Only a new observation can make other input available.
        context.watching = ['worker_failed', 'timeout', 'incomplete_checks', 'incomplete_start_inventory',
          'unmatched_synthetic_item', 'unmatched_receipt'].includes(data.reason);
      }
    } catch (error) {
      if (!analysisIsActive(context)) return;
      if (error.status === 401 || error.status === 403) consent(false);
      else if (items) {
        renderItems({state:'unsupported', reason:'worker_failed', unchanged:true});
        if (error.status === 429) fail(error.message);
      } else fail(error.message);
    } finally {
      context.controller = null;
      if (analysisIsActive(context)) {
        button.disabled = false;
        if (context.live && context.watching && evidence !== undefined && evidence !== personalEvidence.get(slot)) {
          checkForAnalysisChanges();
        }
      }
    }
  }

  for (const form of [nextForm, goalForm]) {
    if (!form) continue;
    form.addEventListener('submit', event => {
      event.preventDefault();
      if (activeAnalysis && form.elements.slot.value === activeAnalysis.slot) updateAnalysis(activeAnalysis, 'manual');
    });
    form.elements.slot.addEventListener('change', () => {
      stopAnalysis();
      activateAnalysis();
      root.scrollTop = 0;
    });
  }

  let lastRoundEvidence;
  function checkForAnalysisChanges() {
    if (activeAnalysis?.mode === 'items' && activeAnalysis.watching && !document.hidden) {
      scheduleAnalysis(activeAnalysis, 650, 'read', true);
    }
  }
  document.addEventListener('hub:round-data', event => {
    const evidence = JSON.stringify(event.detail);
    if (evidence === lastRoundEvidence) return;
    lastRoundEvidence = evidence;
    if (!activeAnalysis?.live) checkForAnalysisChanges();
  });
  let personalEvidence = new Map(), completedEvidence;
  document.addEventListener('hub:personal-data', event => {
    const slot = activeAnalysis?.slot;
    const previous = personalEvidence.get(slot);
    personalEvidence = event.detail;
    if (activeAnalysis?.live && previous !== personalEvidence.get(slot)) checkForAnalysisChanges();
  });
  let lastConsoleEvidence;
  document.addEventListener('hub:console-state', event => {
    if ($('round-center')) return;
    const evidence = JSON.stringify([event.detail.recording?.last_event, event.detail.webhost?.last_success]);
    if (evidence === lastConsoleEvidence) return;
    lastConsoleEvidence = evidence;
    checkForAnalysisChanges();
  });
  document.addEventListener('visibilitychange', checkForAnalysisChanges);
  const ownPlayer=root.querySelector('.progression-own-player');
  if(ownPlayer)ownPlayer.style.setProperty('--player',window.HUB_UI.playerColor(ownPlayer.dataset.playerName));
  for (const button of document.querySelectorAll('[data-reveal-spoilers], [data-live-lock]')) {
    button.addEventListener('click', async () => {
      button.disabled = true;
      const message = button.parentNode.querySelector('[role=alert]') || node('span', '', 'err small');
      message.setAttribute('role', 'alert');
      message.textContent = '';
      try {
        const state = await api('/consent', {reveal: button.hasAttribute('data-live-lock') ? '0' : '1'});
        consent(state.revealed);
      } catch (error) {
        message.textContent = error.message;
        button.after(message);
      } finally { button.disabled = false; }
    });
  }
  liveSlot?.addEventListener('change', () => {
    stopAnalysis();
    nextForm.elements.slot.value = liveSlot.value;
    syncLive();
  });
  document.addEventListener('hub:round-view', syncLive);
  document.addEventListener('visibilitychange', syncLive);
  if (live) consent(revealed);
  if(root.dataset.standalone)open('finder');
})();
