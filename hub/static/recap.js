/* A local export of the authorized retrospective already rendered on this page. */
(() => {
  const t = window.HUB_I18N.t;
  document.addEventListener('click', async event => {
    const button = event.target.closest('[data-recap-export]');
    if (!button) return;
    const recap = button.closest('#round-recap');
    if (recap.dataset.completed !== '1') return;
    const status = recap.querySelector('[data-recap-export-status]');
    button.disabled = true;
    status.hidden = true;
    try {
      await document.fonts.ready;
      const canvas = document.createElement('canvas');
      canvas.width = 1200;
      const ctx = canvas.getContext('2d');
      const theme = getComputedStyle(recap);
      const text = theme.color;
      const muted = getComputedStyle(recap.querySelector('.muted')).color;
      const background = theme.backgroundColor;
      const panel = getComputedStyle(recap.querySelector('[data-recap-metric]')).backgroundColor;
      const font = getComputedStyle(document.body).fontFamily;
      const participants = [...recap.querySelectorAll('.recap-participants li')];
      const records = [...recap.querySelectorAll('[data-record]')];
      const clean = node => node?.textContent.replace(/\s+/g, ' ').trim() || '';

      function draw(measure = false) {
        let y = 72;
        if (!measure) { ctx.fillStyle = background; ctx.fillRect(0, 0, canvas.width, canvas.height); }
        function write(value, x, top, width, size = 24, weight = 400, color = text) {
          ctx.font = `${weight} ${size}px ${font}`;
          ctx.fillStyle = color;
          const lines = [];
          let line = '';
          // Split long unbroken slot/game names without truncating shared content.
          for (const word of String(value).split(/\s+/)) {
            if (line && ctx.measureText(line + ' ' + word).width > width) { lines.push(line); line = ''; }
            for (const char of word) {
              if (ctx.measureText(line + char).width > width) { lines.push(line); line = ''; }
              line += char;
            }
            line += ' ';
          }
          if (line.trim()) lines.push(line.trim());
          for (const row of lines) {
            if (!measure) ctx.fillText(row, x, top + size);
            top += size * 1.4;
          }
          return top;
        }
        y = write(t('Euer gemeinsames Abenteuer'), 72, y, 1056, 22, 600, muted) + 16;
        y = write(clean(recap.querySelector('.recap-title')), 72, y, 1056, 54, 750) + 8;
        y = write(t('Rundenrückblick · ArchipeMANU'), 72, y, 1056, 24, 400, muted) + 36;
        for (const player of participants) {
          y = write([...player.children].map(clean).join(' · '), 72, y, 1056, 24, 500,
            getComputedStyle(player.querySelector('strong')).color) + 8;
        }
        y += 24;
        const metrics = [...recap.querySelectorAll('[data-recap-metric]')];
        metrics.forEach((metric, index) => {
          const x = 72 + index % 2 * 540, top = y + Math.floor(index / 2) * 194;
          if (!measure) { ctx.fillStyle = panel; ctx.beginPath(); ctx.roundRect(x, top, 516, 174, 18); ctx.fill(); }
          write(clean(metric.querySelector('.recap-metric-label')), x + 24, top + 16, 468, 20, 500, muted);
          write(clean(metric.querySelector('.recap-metric-value')), x + 24, top + 64, 468, 48, 750);
          write(clean(metric.querySelector('small')), x + 24, top + 126, 468, 18, 400, muted);
        });
        y += Math.ceil(metrics.length / 2) * 194 + 24;
        if (records.length) y = write(t('Rundenrekorde'), 72, y, 1056, 28, 700) + 16;
        for (const record of records) {
          y = write(clean(record.querySelector('h3')), 72, y, 1056, 22, 600, muted);
          y = write(clean(record.querySelector('strong')) + ' · ' + clean(record.querySelector('p')),
            72, y, 1056, 28, 700) + 20;
        }
        const highlights = [...recap.querySelectorAll('.recap-highlights li')];
        if (highlights.length) y = write(t('Besondere aufgezeichnete Ereignisse'), 72, y, 1056, 26, 700) + 12;
        for (const highlight of highlights) y = write(clean(highlight), 72, y, 1056, 22) + 8;
        for (const note of recap.querySelectorAll(':scope > .status-note, :scope > p.small.muted, .recap-methods p')) {
          y = write(clean(note), 72, y + 12, 1056, 18, 400, muted);
        }
        return Math.ceil(y + 72);
      }
      canvas.height = draw(true);
      draw();
      const blob = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
      if (!blob) throw new Error();
      const url = URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = 'ArchipeMANU-Rueckblick.png';
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch {
      status.textContent = t('Der PNG-Export ist fehlgeschlagen. Bitte erneut versuchen.');
      status.hidden = false;
    } finally { button.disabled = false; }
  });
})();
