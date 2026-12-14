(() => {
  const config = JSON.parse(document.getElementById('ui-configuration').textContent);
  const {t, locale} = window.HUB_I18N;
  let rounds = {};
  let expires;
  let pending = false;

  function paint() {
    for (const root of document.querySelectorAll('[data-hub-round]')) {
      const ids = rounds[root.dataset.hubRound];
      for (const count of root.querySelectorAll('[data-hub-count]')) {
        count.hidden = !ids;
        if (ids) {
          const label = t('{v0} im Hub', {v0: ids.length.toLocaleString(locale)});
          if (count.textContent !== label) count.textContent = label;
        }
      }
      for (const avatar of root.querySelectorAll('[data-hub-user]')) {
        const online = ids?.includes(Number(avatar.dataset.hubUser));
        avatar.classList.toggle('hub-present', !!online);
        if (avatar.closest('.avatar-stack')) {
          avatar.title = avatar.getAttribute('aria-label') + (online ? ' · ' + t('Im Hub anwesend') : '');
          continue;
        }
        if (online) {
          avatar.title = t('Im Hub anwesend');
          avatar.setAttribute('role', 'img');
          avatar.setAttribute('aria-label', avatar.title);
        } else {
          avatar.removeAttribute('title');
          avatar.removeAttribute('role');
          avatar.removeAttribute('aria-label');
        }
      }
    }
  }

  async function beat() {
    if (pending || document.hidden) return;
    pending = true;
    const body = new URLSearchParams();
    for (const root of document.querySelectorAll('[data-hub-round]')) {
      body.append('round', root.dataset.hubRound);
    }
    try {
      const response = await fetch(config.presence, {
        method: 'POST', headers: {'X-CSRF-Token': config.csrf, Accept: 'application/json'},
        body, signal: AbortSignal.timeout(10000)
      });
      if (!response.ok) throw new Error();
      rounds = (await response.json()).rounds;
      clearTimeout(expires);
      expires = setTimeout(() => { rounds = {}; paint(); }, 35000);
    } catch {
      rounds = {};
    } finally {
      pending = false;
      paint();
    }
  }

  document.addEventListener('hub:players', paint);
  document.addEventListener('hub:session-refreshed', paint);
  document.addEventListener('visibilitychange', beat);
  window.addEventListener('pageshow', event => { if (event.persisted) beat(); });
  setInterval(beat, 20000);
  beat();
})();
