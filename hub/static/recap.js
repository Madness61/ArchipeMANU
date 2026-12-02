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
      const muted = getComputedStyle(recap.querySelector('.recap-state')).color;
      const background = theme.backgroundColor;
      const panel = getComputedStyle(recap.querySelector('[data-recap-metric]')).backgroundColor;
      const accent = getComputedStyle(recap.querySelector('.recap-emblem') || recap.querySelector('.recap-heading .icon')).color;
      const border = getComputedStyle(recap.querySelector('.recap-metrics')).borderTopColor;
      const font = getComputedStyle(document.body).fontFamily;
      const participants = [...recap.querySelectorAll('.recap-participants li')];
      const records = [...recap.querySelectorAll('[data-record]')];
      const clean = node => node?.textContent.replace(/\s+/g, ' ').trim() || '';
      const iconRef = record => record?.querySelector('use')?.getAttribute('href');
      const spriteUrl = iconRef(records[0])?.split('#')[0];
      const sprite = spriteUrl ? await fetch(spriteUrl).then(response => response.text()).then(svg =>
        new DOMParser().parseFromString(svg, 'image/svg+xml')).catch(() => null) : null;

      function recordIcon(record, x, y, size) {
        const symbol = sprite?.getElementById(iconRef(record)?.split('#')[1]);
        if (!symbol) return;
        ctx.save();
        ctx.translate(x, y);
        ctx.scale(size / 24, size / 24);
        ctx.strokeStyle = accent;
        ctx.lineWidth = 1.7;
        ctx.lineCap = 'round';
        ctx.lineJoin = 'round';
        for (const shape of symbol.children) {
          if (shape.localName === 'path') ctx.stroke(new Path2D(shape.getAttribute('d')));
          if (shape.localName === 'circle') {
            ctx.beginPath();
            ctx.arc(Number(shape.getAttribute('cx')), Number(shape.getAttribute('cy')), Number(shape.getAttribute('r')), 0, Math.PI * 2);
            ctx.stroke();
          }
        }
        ctx.restore();
      }

      function draw(measure = false) {
        let y = 72;
        if (!measure) { ctx.fillStyle = background; ctx.fillRect(0, 0, canvas.width, canvas.height); }
        function write(value, x, top, width, size = 24, weight = 400, color = text, dry = false) {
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
            if (!measure && !dry) ctx.fillText(row, x, top + size);
            top += size * 1.4;
          }
          return top;
        }
        function box(x, top, width, height, featured = false) {
          if (measure) return;
          ctx.fillStyle = panel;
          ctx.strokeStyle = border;
          ctx.beginPath();
          ctx.roundRect(x, top, width, height, 12);
          ctx.fill();
          ctx.stroke();
          if (featured) {
            ctx.fillStyle = accent;
            ctx.fillRect(x + 13, top, width - 26, 3);
          }
        }
        y = write(button.dataset.roundName, 72, y, 1056, 54, 750) + 8;
        y = write(clean(recap.querySelector('.recap-state')), 72, y, 1056, 24, 400, muted) + 36;
        const metrics = [...recap.querySelectorAll('[data-recap-metric]')];
        const metricWidth = 1056 / metrics.length;
        metrics.forEach((metric, index) => {
          const x = 72 + index * metricWidth;
          box(x, y, metricWidth - 8, 151, index === 0);
          write(clean(metric.querySelector('.recap-metric-label')), x + 15, y + 13, metricWidth - 37, 18, 500, muted);
          write(clean(metric.querySelector('.recap-metric-value')), x + 15, y + 58, metricWidth - 37, 39, 750);
          write(clean(metric.querySelector('small')), x + 15, y + 113, metricWidth - 37, 16, 400, muted);
        });
        y += 175;
        if (participants.length) y = write(t('Spieler und Spiel'), 72, y, 1056, 27, 700) + 10;
        for (const player of participants) {
          y = write([...player.children].map(clean).join(' · '), 72, y, 1056, 22, 500,
            getComputedStyle(player.querySelector('strong')).color) + 5;
        }
        y += 27;
        if (records.length) y = write(t('Rundenrekorde'), 72, y, 1056, 28, 700) + 16;
        function recordText(record, x, top, width, featured, dry = false) {
          const title = clean(record.querySelector('h3'));
          const winners = clean(record.querySelector('strong')) + ' · ' + clean(record.querySelector('p'));
          const explanation = clean(record.querySelector('small'));
          if (!measure && !dry) recordIcon(record, x, top + 2, 20);
          top = write(title, x + 27, top, width - 27, 19, 650, featured ? accent : muted, dry);
          top = write(winners, x, top + 4, width, featured ? 26 : 22, 700, text, dry);
          return write(explanation, x, top + 4, width, 16, 400, muted, dry);
        }
        const featured = records.filter(record => record.classList.contains('recap-featured'));
        for (let index = 0; index < featured.length; index += 2) {
          const pair = featured.slice(index, index + 2);
          const height = Math.max(...pair.map(record => recordText(record, 0, 0, 476, true, true))) + 29;
          pair.forEach((record, col) => {
            const x = 72 + col * 530;
            box(x, y, 513, height, true);
            recordText(record, x + 18, y + 13, 476, true);
          });
          y += height + 12;
        }
        for (const record of records.slice(featured.length)) y = recordText(record, 72, y, 1056, false) + 14;
        const highlights = [...recap.querySelectorAll('.recap-highlights li')];
        if (highlights.length) y = write(t('Aufgezeichnete Spielziele'), 72, y, 1056, 26, 700) + 12;
        for (const highlight of highlights) y = write(clean(highlight), 72, y, 1056, 22) + 8;
        for (const note of recap.querySelectorAll(':scope > .status-note, :scope > p.small.muted, .recap-export-data > p, .recap-methods p')) {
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
