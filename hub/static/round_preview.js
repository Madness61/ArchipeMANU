(() => {
  const panel = document.getElementById('round-preview');
  if (!panel) return;
  const {t} = window.HUB_I18N;
  const feedback = document.getElementById('round-preview-feedback');
  const body = () => document.getElementById('round-preview-body');
  const race = () => document.querySelector('#generate-round [name="race"]')?.checked;
  const working = state => ['waiting', 'running'].includes(state);
  let timer;
  let request;

  function schedule() {
    clearTimeout(timer);
    timer = undefined;
    if (working(body()?.dataset.state)) timer = setTimeout(refresh, 2000);
  }

  async function refresh(form) {
    clearTimeout(timer);
    timer = undefined;
    request?.abort();
    request = new AbortController();
    const current = request;
    const url = new URL(panel.dataset.url, location.href);
    const raceSelected = race();
    if (raceSelected != null) url.searchParams.set('race', raceSelected ? '1' : '0');
    try {
      const response = await fetch(url, {
        method: form ? 'POST' : 'GET',
        body: form ? new FormData(form) : undefined,
        headers: {Accept: 'application/json'},
        signal: AbortSignal.any([current.signal, AbortSignal.timeout(10000)])
      });
      if (response.status === 401) {
        const auth = await response.json().catch(() => ({}));
        window.HUB_AUTH_REQUIRED?.(auth.login_url);
      }
      if (!response.ok || response.redirected) throw new Error('status');
      const result = await response.json();
      if (current !== request || !body()) return;
      body().innerHTML = result.html;
      body().dataset.state = result.state;
      body().dataset.race = result.state === 'race' ? '1' : '0';
      body().hidden = false;
      feedback.hidden = true;
      schedule();
    } catch (error) {
      if (current !== request || !body()) return;
      feedback.textContent = t('Der Vorschau-Status konnte nicht geladen werden. Aktualisiere die Runde oder versuche es erneut.');
      feedback.hidden = false;
      if (form) form.querySelector('button').disabled = false;
    }
  }

  panel.addEventListener('submit', event => {
    if (!event.target.matches('[data-preview-start]')) return;
    event.preventDefault();
    event.target.querySelector('button').disabled = true;
    refresh(event.target);
  });
  document.addEventListener('change', event => {
    if (!event.target.matches('#generate-round [name="race"]')) return;
    if (!body()) return;
    body().hidden = true;
    refresh();
  });
  document.addEventListener('hub:session-refreshed', () => {
    const next = body();
    if (!next) return;
    const raceSelected = race();
    if (raceSelected != null && raceSelected !== (next.dataset.race === '1')) {
      next.hidden = true;
      if (!timer) refresh();
    } else {
      schedule();
    }
  });
  schedule();
})();
