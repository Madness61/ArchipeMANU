(() => {
  "use strict";
  const root = document.getElementById("live-dashboard");
  if (!root) return;

  const $ = id => document.getElementById(id);
  const { t, locale } = window.HUB_I18N;
  const formatter = new Intl.NumberFormat(locale, { maximumFractionDigits: 1 });
  const number = value => value == null ? "—" : formatter.format(value);
  const percent = value => value == null ? "—" : number(value) + " %";
  const date = value => value == null ? "—" : new Date(value).toLocaleString(locale, {
    dateStyle: "medium", timeStyle: "medium"
  });
  let colors = new Map();
  const color = name => colors.get(name) || window.HUB_UI.playerColor(name);
  const clamp = n => Math.max(0, Math.min(100, n));
  const el = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  const set = (id, value) => {
    const node = $(id);
    if (node.textContent !== String(value)) node.textContent = value;
  };
  const svgNode = (tag, attributes = {}) => {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    Object.entries(attributes).forEach(([name, value]) => node.setAttribute(name, value));
    return node;
  };
  const timeFormatter = (first, last) => {
    const from = new Date(first), to = new Date(last);
    const options = { hour: "2-digit", minute: "2-digit" };
    if (from.toDateString() !== to.toDateString()) Object.assign(options, { month: "short", day: "numeric" });
    if (from.getFullYear() !== to.getFullYear()) options.year = "2-digit";
    return new Intl.DateTimeFormat(locale, options);
  };

  // Compress only confirmed gaps. Values, timestamps and segment boundaries
  // stay untouched, including when mapping axis labels back to calendar time.
  function timeScale(first, last, gaps) {
    const compact = $('live-time-scale').value === 'compact';
    const intervals = [];
    for (const [start, end] of [...gaps].sort((a, b) => a[0] - b[0])) {
      const a = Math.max(start, first), b = Math.min(end, last);
      if (b <= a) continue;
      const previous = intervals.at(-1);
      if (previous && a <= previous.end) previous.end = Math.max(previous.end, b);
      else intervals.push({start:a, end:b});
    }
    const duration = last - first;
    const recorded = intervals.reduce((span, gap) => span - (gap.end - gap.start), duration);
    const cap = compact && recorded > 0 ? recorded / Math.max(20, intervals.length * 4) : Infinity;
    let removed = 0;
    for (const gap of intervals) {
      gap.left = gap.start - first - removed;
      gap.width = Math.min(cap, gap.end - gap.start);
      removed += gap.end - gap.start - gap.width;
      gap.removed = removed;
    }
    const span = duration - removed;
    function project(value, inverse) {
      let lo = 0, hi = intervals.length;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if ((inverse ? intervals[mid].left : intervals[mid].start) <= value) lo = mid + 1;
        else hi = mid;
      }
      const gap = intervals[lo - 1];
      if (!gap) return inverse ? first + value : value - first;
      const length = gap.end - gap.start;
      if (inverse) return value >= gap.left + gap.width ? first + value + gap.removed
        : gap.start + (value - gap.left) * length / gap.width;
      return value >= gap.end ? value - first - gap.removed
        : gap.left + (value - gap.start) * gap.width / length;
    }
    return {
      position: time => span ? project(time, false) / span : 0.5,
      timestamp: ratio => project(ratio * span, true)
    };
  }

  class Chart {
    constructor(container) {
      this.container = container;
      this.hidden = new Set();
      this.svg = svgNode("svg", { role: "img", "aria-label": t("Gemessener Verlauf, Details über den Zeitregler darunter") });
      this.grid = svgNode("g");
      this.paths = svgNode("g");
      this.cursor = svgNode("line", { class: "chart-cursor", visibility: "hidden" });
      this.svg.append(this.grid, this.paths, this.cursor);
      this.tooltip = el("div", null, "chart-tooltip");
      this.tooltip.hidden = true;
      this.legend = el("div", null, "chart-legend");
      this.empty = el("p", null, "chart-empty muted");
      this.rangeLabel = el("label", t("Zeitpunkt im Diagramm"), "chart-range small muted");
      this.range = el("input");
      this.range.type = "range";
      this.range.min = "0";
      this.rangeLabel.append(this.range);
      container.append(this.empty, this.svg, this.legend, this.tooltip, this.rangeLabel);
      this.svg.addEventListener("pointermove", event => {
        if (!this.points.length) return;
        const bounds = this.svg.getBoundingClientRect();
        const target = event.clientX - bounds.left;
        let nearest = 0;
        this.points.forEach((point, index) => {
          if (Math.abs(this.x(point.time) - target) < Math.abs(this.x(this.points[nearest].time) - target)) nearest = index;
        });
        this.show(nearest);
      });
      this.svg.addEventListener("pointerleave", () => { if (document.activeElement !== this.range) this.hide(); });
      this.range.addEventListener("focus", () => this.show(Number(this.range.value)));
      this.range.addEventListener("input", () => this.show(Number(this.range.value)));
      this.range.addEventListener("blur", () => this.hide());
      this.resize = new ResizeObserver(() => this.draw());
      this.resize.observe(this.svg);
    }

    update(points, series, options = {}) {
      const current = this.points?.[Number(this.range.value)]?.at;
      this.points = points.map(point => ({ ...point, time: Date.parse(point.at) }));
      this.series = series;
      this.options = options;
      const available = !!points.length;
      this.empty.hidden = available;
      this.empty.textContent = options.empty || t("Für diesen Zeitraum liegen keine Messpunkte vor.");
      this.svg.hidden = this.legend.hidden = this.rangeLabel.hidden = !available;
      if (!available) {
        this.hide();
        return;
      }
      this.range.max = String(points.length - 1);
      const old = points.findIndex(point => point.at === current);
      this.range.value = String(old < 0 ? points.length - 1 : old);
      const signature = JSON.stringify(series.map(({ key, label }) => [key, label]));
      if (this.signature !== signature) {
        this.legend.replaceChildren(...series.map((series, index) => {
          const button = el("button", series.label);
          button.type = "button";
          button.style.setProperty("--series", series.color);
          button.style.setProperty("--series-pattern", index % 4 === 1 ? "dashed" : index % 4 === 2 ? "dotted" : "solid");
          button.setAttribute("aria-pressed", String(!this.hidden.has(series.key)));
          button.addEventListener("click", () => {
            if (this.hidden.delete(series.key)) button.setAttribute("aria-pressed", "true");
            else {
              this.hidden.add(series.key);
              button.setAttribute("aria-pressed", "false");
            }
            this.draw();
          });
          return button;
        }));
        this.signature = signature;
      }
      [...this.legend.children].forEach((button, index) => button.style.setProperty("--series", series[index].color));
      this.draw();
    }

    x(time) {
      return this.left + this.scale.position(time) * (this.right - this.left);
    }

    draw() {
      if (!this.points?.length || !this.svg.clientWidth) return;
      const width = this.svg.clientWidth, height = this.svg.clientHeight;
      this.left = 47;
      this.right = width - 18;
      this.first = this.points[0].time;
      this.last = this.points.at(-1).time;
      const top = 14, bottom = height - 33;
      const maximum = this.options.maximum || 100;
      const axisDate = timeFormatter(this.first, this.last);
      const y = value => bottom - Math.max(0, Math.min(maximum, value)) / maximum * (bottom - top);
      this.svg.setAttribute("viewBox", "0 0 " + width + " " + height);
      this.grid.replaceChildren();
      this.paths.replaceChildren();
      const gaps = this.options.gaps || this.points.flatMap((point, index) =>
        index && point.continuity !== this.points[index - 1].continuity
          ? [[this.points[index - 1].time, point.time]] : []);
      this.scale = timeScale(this.first, this.last, gaps);
      for (const [start, end] of gaps) {
        const a = Math.max(start, this.first), b = Math.min(end, this.last);
        if (b <= a) continue;
        this.grid.append(svgNode("rect", { x: this.x(a), y: top, width: this.x(b) - this.x(a), height: bottom - top, class: "chart-gap" }));
        for (const edge of [a, b]) this.grid.append(svgNode("line", { x1: this.x(edge), x2: this.x(edge), y1: top, y2: bottom, class: "chart-gap-edge" }));
      }
      const ticks = Math.min(4, maximum);
      for (let index = 0; index <= ticks; index++) {
        const value = maximum * index / ticks, ordinate = y(value);
        this.grid.append(svgNode("line", { x1: this.left, x2: this.right, y1: ordinate, y2: ordinate, class: "chart-grid" }));
        const label = svgNode("text", { x: this.left - 8, y: ordinate + 4, "text-anchor": "end" });
        label.textContent = this.options.maximum ? number(value) : number(value) + "%";
        this.grid.append(label);
      }
      const labelCount = this.first === this.last || this.last - this.first < 60000 ? 1 : Math.max(2, Math.floor(width / 146));
      for (let index = 0; index < labelCount; index++) {
        const ratio = labelCount === 1 ? 0.5 : index / (labelCount - 1);
        const label = svgNode("text", {
          x: this.left + (this.right - this.left) * ratio, y: bottom + 22,
          "text-anchor": ratio === 0 ? "start" : ratio === 1 ? "end" : "middle"
        });
        label.textContent = axisDate.format(this.scale.timestamp(ratio));
        this.grid.append(label);
      }
      this.series.forEach((series, index) => {
        if (this.hidden.has(series.key)) return;
        let path = "", previous = null;
        this.points.forEach((point, pointIndex) => {
          const value = series.get(point);
          if (value == null) {
            previous = null;
            return;
          }
          const x = this.x(point.time), ordinate = y(value);
          const segment = next => next.continuity ?? next.segment;
          const connected = previous && !point.isolated && !previous.isolated && segment(previous) === segment(point);
          path += connected ? series.step ? "H" + x + "V" + ordinate : "L" + x + "," + ordinate : "M" + x + "," + ordinate;
          const next = this.points[pointIndex + 1];
          if (!connected && (!next || point.isolated || next.isolated || segment(next) !== segment(point) || series.get(next) == null)) {
            this.paths.append(svgNode("circle", { cx: x, cy: ordinate, r: 3, fill: series.color }));
          }
          if (series.goal?.(point)) {
            const marker = svgNode("path", { d: "M" + x + "," + (ordinate - 6) + "l6 6-6 6-6-6z",
              class: "chart-goal", fill: series.color });
            const title = svgNode("title");
            title.textContent = series.label + " · " + t("Ziel erreicht") + " · " + date(point.time);
            marker.append(title);
            this.paths.append(marker);
          }
          previous = point;
        });
        this.paths.prepend(svgNode("path", { d: path, stroke: series.color,
          "stroke-dasharray": ["none", "8 4", "2 4", "10 4 2 4"][index % 4], class: "chart-line" }));
      });
      this.cursor.setAttribute("y1", top);
      this.cursor.setAttribute("y2", bottom);
      if (!this.tooltip.hidden) this.show(Number(this.range.value));
    }

    show(index) {
      const point = this.points[index];
      if (!point) return;
      this.range.value = String(index);
      const rows = this.series.filter(series => !this.hidden.has(series.key) && series.get(point) != null);
      const lines = rows.map(series => series.label + " · " + (series.describe?.(point) ?? number(series.get(point))));
      this.tooltip.replaceChildren(el("strong", date(point.time)), ...lines.map(line => el("span", line)));
      this.tooltip.hidden = false;
      this.cursor.setAttribute("x1", this.x(point.time));
      this.cursor.setAttribute("x2", this.x(point.time));
      this.cursor.setAttribute("visibility", "visible");
      this.range.setAttribute("aria-valuetext", [date(point.time), ...lines].join(", "));
    }

    hide() {
      this.tooltip.hidden = true;
      this.cursor.setAttribute("visibility", "hidden");
    }
  }

  function renderBars(container, rows, maximum) {
    const signature = JSON.stringify([maximum, rows, rows.map(row => color(row.name))]);
    if (container.dataset.signature === signature) return;
    container.dataset.signature = signature;
    const focus = container.contains(document.activeElement) ? document.activeElement.dataset.player : null;
    const scale = el("div", null, "stat-bar-axis");
    const ticks = [...new Set([0, Math.floor(maximum / 2), maximum])];
    scale.setAttribute("aria-hidden", "true");
    for (const tick of ticks) {
      const label = el("span", number(tick));
      label.style.left = (maximum ? tick / maximum * 100 : 0) + "%";
      scale.append(label);
    }
    const list = el("ol", null, "stat-bar-rows");
    for (const row of rows) {
      const line = el("li", null, "stat-bar-row");
      const name = el("span", row.name, "stat-slot");
      const track = el("div", null, "stat-bar-track");
      const total = el("strong", number(row.total));
      if (row.description) {
        const label = el("span", row.description, "stat-bar-tooltip");
        track.tabIndex = 0;
        track.dataset.player = row.name;
        track.setAttribute("role", "img");
        track.setAttribute("aria-label", row.name + " · " + row.description);
        track.append(label);
      }
      line.style.setProperty("--player", color(row.name));
      for (const segment of row.segments) {
        if (!segment.count) continue;
        const span = el("span", null, "stat-bar-segment");
        span.dataset.class = segment.kind || "";
        span.style.width = segment.count / (maximum || 1) * 100 + "%";
        track.append(span);
      }
      line.append(name, track, total);
      list.append(line);
    }
    container.replaceChildren(scale, list);
    if (focus !== null) [...list.querySelectorAll("[data-player]")].find(node => node.dataset.player === focus)?.focus({ preventScroll: true });
  }

  window.HUB_UI.Chart = Chart;
  window.HUB_UI.statistics = { $, t, el, set, number, percent, date, color, timeFormatter, renderBars, timeScale };

  const pages = {
    overview: "overview", players: "overview", history: "overview", comparisons: "overview",
    "player-progress": "overview", "progress-history": "overview", interactions: "interactions",
    "item-matrix": "interactions", "item-classes": "interactions", "trap-matrix": "interactions",
    deathlinks: "deathlinks", "deathlink-ranking": "deathlinks", "deathlink-events": "deathlinks",
    records: "records", "goal-events": "records", "record-hints": "records", events: "records"
  };

  function showTab(target, scroll = false) {
    const name = pages[target] || "overview";
    for (const button of root.querySelectorAll("[data-tab]")) {
      const selected = button.dataset.tab === name;
      button.setAttribute("aria-selected", String(selected));
      button.tabIndex = selected ? 0 : -1;
      $("live-" + button.dataset.tab).hidden = !selected;
    }
    if (target === "trap-matrix") {
      $("live-item-class").value = "trap";
      $("live-item-class").dispatchEvent(new Event("change"));
    }
    if (scroll) followAnchor(target);
  }

  function followAnchor(target) {
    const id = { "trap-matrix": "item-matrix", events: "goal-events" }[target] || target;
    const section = $("live-" + id);
    if (!section || section.getAttribute("role") === "tabpanel") return;
    if (section.matches("details")) section.open = true;
    requestAnimationFrame(() => section.scrollIntoView({ block: "start" }));
  }

  const tabs = [...root.querySelectorAll("[data-tab]")];
  const anchorTarget = () => location.hash.replace(/^#live-/, "");
  function selectTab(name) {
    history.replaceState(null, "", "#live-" + name);
    showTab(name);
  }
  tabs.forEach((button, index) => {
    button.addEventListener("click", () => selectTab(button.dataset.tab));
    button.addEventListener("keydown", event => {
      const next = { ArrowRight: (index + 1) % tabs.length, ArrowLeft: (index + tabs.length - 1) % tabs.length,
        Home: 0, End: tabs.length - 1 }[event.key];
      if (next == null) return;
      event.preventDefault();
      tabs[next].focus();
      selectTab(tabs[next].dataset.tab);
    });
  });
  root.addEventListener("click", event => {
    const link = event.target.closest('#round-recap a[href^="#live-"]');
    if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    history.pushState(null, "", link.hash);
    showTab(anchorTarget(), true);
  });
  window.addEventListener("hashchange", () => showTab(anchorTarget(), true));
  showTab(anchorTarget(), true);

  const players = new Map(), covers = new Map([...root.querySelectorAll("[data-player-cover]")]
    .map(template => [template.dataset.playerCover, template]));
  const goalLabel = goal => goal === true ? t("Ziel erreicht") : goal === false ? t("Ziel offen") : t("Zielstatus unbekannt");

  function playerRow(player) {
    const row = el("li", null, "stat-player-row");
    const identity = el("div", null, "stat-player-identity");
    const names = el("div");
    const button = el("button", player.name, "stat-player-name");
    const game = el("small", player.game, "muted");
    const track = el("div", null, "stat-player-track");
    const fill = el("span");
    const progress = el("strong", null, "stat-player-percent");
    const checks = el("span", null, "stat-player-checks");
    const goal = el("span", null, "stat-player-goal");
    const panel = el("div", null, "stat-player-detail");
    const details = el("p", null, "small muted");
    button.type = "button";
    button.setAttribute("aria-label", player.name);
    button.setAttribute("aria-expanded", "false");
    panel.hidden = true;
    names.append(button, game);
    const cover = covers.get(player.name);
    if (cover) identity.append(cover.content.cloneNode(true));
    identity.append(names);
    track.append(fill);
    panel.append(details);
    row.append(identity, track, progress, checks, goal, panel);
    button.addEventListener("click", () => {
      const open = panel.hidden;
      for (const entry of players.values()) {
        entry.panel.hidden = true;
        entry.button.setAttribute("aria-expanded", "false");
      }
      panel.hidden = !open;
      button.setAttribute("aria-expanded", String(open));
    });
    return { row, button, panel, details, track, fill, progress, checks, goal };
  }

  let state = null, timer, inflight = false, recapVersion = "", recapMarkup = "", historyVersion = "";
  let chartPoints = [], historySampled = false, chartSignature = "";
  const historyChart = new Chart($("history-chart"));
  historyChart.update([], []);

  function renderPlayers() {
    const source = state?.overview?.players || [];
    const sorted = [...source], sort = $("live-player-sort").value;
    if (sort === "name") sorted.sort((a, b) => a.name.localeCompare(b.name, locale));
    if (sort === "progress") sorted.sort((a, b) => (b.progress ?? -1) - (a.progress ?? -1));
    if (sort === "goal") sorted.sort((a, b) => (b.goal == null ? -1 : Number(b.goal)) - (a.goal == null ? -1 : Number(a.goal)));
    const list = $("live-player-rows"), focused = list.contains(document.activeElement) ? document.activeElement : null;
    for (const [name, entry] of players) {
      if (!source.some(player => player.name === name)) {
        entry.row.remove();
        players.delete(name);
      }
    }
    sorted.forEach((player, index) => {
      if (!players.has(player.name)) players.set(player.name, playerRow(player));
      const { row, details, track, fill, progress, checks, goal } = players.get(player.name);
      row.style.setProperty("--player", color(player.name));
      track.dataset.unknown = String(player.progress == null);
      fill.style.width = player.progress == null ? "0%" : clamp(player.progress) + "%";
      progress.textContent = percent(player.progress);
      checks.textContent = number(player.checks) + " / " + number(player.total);
      goal.textContent = (player.goal === true ? "✓ " : "") + goalLabel(player.goal);
      goal.dataset.reached = String(player.goal === true);
      details.textContent = t("Letzter erfolgreicher Datenstand") + " · " + date(player.observed_at)
        + (player.stale && player.observed_at ? " · " + t("Älterer Stand") : "")
        + (player.received == null ? "" : " · " + t("Empfangene Items") + " " + number(player.received));
      if (list.children[index] !== row) list.insertBefore(row, list.children[index] || null);
    });
    if (focused && document.activeElement !== focused && focused.isConnected) focused.focus({ preventScroll: true });
    $("live-no-players").hidden = !!sorted.length;
  }

  function renderHistory() {
    const labels = state.tracker_slots || {};
    const byName = new Map((state.overview?.players || []).map(player => [player.name, player]));
    const points = chartPoints.map(point => ({ ...point, slots: new Map(point.players.map(player => [player.key, player])) }));
    const series = Object.entries(labels).flatMap(([key, name]) => {
      const slot = byName.get(name);
      if (!slot) return [];
      const find = point => {
        const player = point.slots.get(key);
        return player?.game === slot.game ? player : null;
      };
      return [{ key: name, label: name, color: color(name), get: point => find(point)?.progress ?? null,
        goal: point => !!find(point) && point.goal_markers.includes(key),
        describe: point => {
          const player = find(point);
          return percent(player.progress) + " · " + number(player.checks) + " / " + number(player.total) + " " + t("Checks")
            + (point.goal_markers.includes(key) ? " · " + t("Ziel erreicht") : "");
        }
      }];
    });
    const drawable = points.filter(point => series.some(line => line.get(point) != null));
    const signature = JSON.stringify([historyVersion, points[0]?.id, points.length, series.map(s => [s.key, s.color]), state.seed_matches]);
    if (signature === chartSignature) return;
    chartSignature = signature;
    historyChart.update(drawable.length ? points : [], series, {
      empty: state.manual_endpoint ? t("Für die manuell gespeicherte Serveradresse ist kein bestätigter Tracker-Verlauf verfügbar.") : null
    });
    const hasGap = points.some((point, index) => index > 0 && point.continuity !== points[index - 1].continuity);
    const hasGoal = points.some(point => point.goal_markers.length);
    const notes = [hasGoal && t("◆ Aufgezeichnete Zielerreichung"), hasGap && t("Schattierung markiert Aufzeichnungslücken oder Tracker-Resets."),
      historySampled && t("Für die Anzeige wurden echte Messpunkte ausgewählt.")].filter(Boolean);
    $("live-history-caption").hidden = !notes.length;
    set("live-history-caption", notes.join(" · "));
    $("live-measurements").hidden = !points.length;
    const table = $("live-history-table");
    if ($("live-measurements").open) renderMeasurements(table);
  }

  function renderMeasurements(table) {
    table.replaceChildren(...chartPoints.map(point => {
      const row = el("tr");
      row.append(...[date(point.at), number(point.segment), number(point.checks), percent(point.progress),
        point.known_goals ? number(point.goals) + " / " + number(point.known_goals) : "—"].map(value => el("td", value)));
      return row;
    }));
  }

  function renderRecap(markup) {
    if (!markup || markup === recapMarkup) return;
    recapMarkup = markup;
    const current = $("round-recap");
    const next = new DOMParser().parseFromString(markup, "text/html").getElementById("round-recap");
    if (!next) return;
    for (const details of current.querySelectorAll("details[id]")) {
      const replacement = next.querySelector("#" + details.id);
      if (replacement) replacement.open = details.open;
    }
    const active = current.contains(document.activeElement) ? document.activeElement : null;
    let replacement = null;
    if (active?.closest("[data-record]")) replacement = next.querySelector('[data-record="' + active.closest("[data-record]").dataset.record + '"] a');
    if (active?.matches("summary") && active.parentElement.id) replacement = next.querySelector("#" + active.parentElement.id + " summary");
    if (active?.matches("[data-recap-export]")) replacement = next.querySelector("[data-recap-export]");
    current.replaceWith(next);
    for (const stamp of next.querySelectorAll("time[data-local-date]")) {
      stamp.textContent = new Date(stamp.dateTime).toLocaleString(locale, {
        day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit"
      });
    }
    if (active) (replacement || $("tab-records")).focus({ preventScroll: true });
    if (anchorTarget() === "goal-events" || anchorTarget() === "record-hints") {
      const details = $("live-" + anchorTarget());
      if (details) details.open = true;
    }
  }

  function render(payload) {
    const changedRoom = state && (state.connection_id !== payload.connection_id
      || Boolean(state.manual_endpoint) !== Boolean(payload.manual_endpoint));
    if (changedRoom) {
      for (const entry of players.values()) {
        entry.panel.hidden = true;
        entry.button.setAttribute("aria-expanded", "false");
      }
      chartPoints = [];
      historyChart.hidden.clear();
      historyChart.signature = null;
    }
    state = { ...(changedRoom ? null : state), ...payload };
    if (payload.recap_version) recapVersion = payload.recap_version;
    if (payload.stat_colors) colors = new Map(Object.entries(payload.stat_colors));
    renderRecap(payload.recap_html);
    if (payload.history) {
      chartPoints = payload.history;
      historySampled = payload.history_sampled;
      historyVersion = payload.history_version;
    }
    const overview = state.overview || {};
    const roster = overview.players || [];
    set("kpi-checks", percent(overview.progress));
    set("kpi-checks-detail", number(overview.checks) + " / " + number(overview.total) + " " + t("Checks"));
    set("kpi-goals", overview.known_goals ? number(overview.goals) + " / " + number(overview.known_goals) : "—");
    set("kpi-goals-detail", roster.length > overview.known_goals
      ? t("{v0} Zielstatus unbekannt", { v0: number(roster.length - overview.known_goals) }) : "");
    set("kpi-sends", number(state.exchange?.foreign));
    set("kpi-sends-detail", state.exchange?.partial ? t("Teilaufzeichnung") : "");
    set("kpi-deaths", number(state.deathlinks?.total));
    const warning = !payload.manual_endpoint && payload.error ? t(payload.error) + (payload.updated_at ? " " + t("Der letzte erfolgreiche Datenstand bleibt sichtbar.") : "")
      : roster.some(player => player.progress > 100) ? t("Die gemeldeten Checks überschreiten die verfügbaren Gesamtzahlen.")
      : !payload.manual_endpoint && payload.stale && payload.updated_at && !payload.completed ? t("Der Tracker-Datenstand ist älter als zwei Minuten.") : "";
    $("live-warning").hidden = !warning;
    set("live-warning", warning);
    $("live-seed-warning").hidden = payload.manual_endpoint || payload.seed_matches !== false || !payload.updated_at;
    const localStatus = state.deathlinks?.state === "recording" ? t("Hub-Aufzeichnung aktiv") : t("Kein WebHost-Tracker verbunden");
    const trackerStatus = payload.manual_endpoint ? t("Daten aus dem Hub-Journal")
      : payload.stale ? t("Tracker-Datenstand ausstehend") : t("Tracker verbunden");
    set("live-status-chip", payload.completed ? t("Historische Auswertung") : payload.state === "not_linked"
      ? localStatus : trackerStatus);
    const updatedAt = overview.updated_at || (payload.manual_endpoint ? null : payload.updated_at);
    set("live-update", t("Letzter erfolgreicher Datenstand") + " · " + date(updatedAt));
    set("live-room-code", payload.room_id || t("Noch kein Raum verbunden"));
    set("live-port", payload.room?.port ?? "—");
    set("live-recording", date(payload.recording_since));
    set("live-room-activity", date(payload.room?.last_activity));
    $("live-room-link").hidden = !payload.room_url;
    if (payload.room_url) $("live-room-link").href = payload.room_url;
    $("live-tracker-link").hidden = !payload.tracker_id || !payload.seed_matches || payload.race;
    if (!$("live-tracker-link").hidden) $("live-tracker-link").href = "https://archipelago.gg/tracker/" + encodeURIComponent(payload.tracker_id);
    if (payload.overview || changedRoom) renderPlayers();
    renderHistory();
    if (Object.hasOwn(payload, "exchange")) document.dispatchEvent(new CustomEvent("hub:live-statistics", { detail: { ...state, changedRoom } }));
  }

  let queued = false;
  async function load(manual = false, windowChanged = false) {
    if (inflight) {
      queued ||= windowChanged;
      return;
    }
    if (document.hidden && !manual && !windowChanged) return;
    clearTimeout(timer);
    inflight = true;
    if (manual) $("live-refresh").setAttribute("aria-busy", "true");
    const windowValue = $("live-window").value;
    const params = new URLSearchParams({ statistics: "1", recap: "1", recap_version: recapVersion,
      window: windowValue, history_version: historyVersion });
    try {
      const response = await fetch((manual ? root.dataset.refreshUrl : root.dataset.url) + "?" + params, {
        method: manual ? "POST" : "GET",
        cache: "no-store",
        signal: AbortSignal.timeout(15000),
        headers: { Accept: "application/json", ...(manual ? { "X-CSRF-Token": root.dataset.csrf } : {}) }
      });
      if (response.status === 401) {
        const auth = await response.json().catch(() => ({}));
        window.HUB_AUTH_REQUIRED?.(auth.login_url);
      }
      if (!response.ok) throw new Error(t("Der Datenstand konnte nicht geladen werden."));
      const payload = await response.json();
      if (windowValue === $("live-window").value) render(payload);
    } catch (error) {
      set("live-warning", error.name === "TimeoutError" ? t("Der Abruf dauert zu lange.") : t("Der Datenstand konnte nicht geladen werden."));
      $("live-warning").hidden = false;
      if (!state?.completed) set("live-status-chip", t("Verbindung unterbrochen"));
    } finally {
      inflight = false;
      $("live-refresh").removeAttribute("aria-busy");
      if (queued) {
        queued = false;
        load(false, true);
      } else if (!state?.completed && !document.hidden) timer = setTimeout(load, state?.refresh_pending ? 1200 : 5000);
    }
  }

  $("live-refresh").addEventListener("click", () => load(true));
  $("live-window").addEventListener("change", () => load(false, true));
  $("live-time-scale").addEventListener("change", () => historyChart.draw());
  $("live-player-sort").addEventListener("change", renderPlayers);
  $("live-measurements").addEventListener("toggle", () => {
    if ($("live-measurements").open) renderMeasurements($("live-history-table"));
  });
  function presentation(active) {
    document.body.classList.toggle("live-presenting", active);
    $("live-present").setAttribute("aria-pressed", String(active));
    set("live-present", active ? t("Präsentation beenden") : t("Präsentationsmodus"));
  }
  $("live-present").addEventListener("click", async () => {
    const active = !document.body.classList.contains("live-presenting");
    presentation(active);
    if (active) {
      selectTab("overview");
      try { await document.documentElement.requestFullscreen?.(); } catch { /* The full-width layout also works in a window. */ }
    } else if (document.fullscreenElement) {
      await document.exitFullscreen();
    }
  });
  document.addEventListener("fullscreenchange", () => { if (!document.fullscreenElement) presentation(false); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !state?.completed) load(); });
  window.addEventListener("pagehide", () => clearTimeout(timer));
  load();
})();
