(() => {
  "use strict";
  const root = document.getElementById("live-deathlinks");
  if (!root) return;

  const { $, t, el, set, number, date, color, timeFormatter, renderBars, timeScale } = window.HUB_UI.statistics;
  const chart = new window.HUB_UI.Chart($("deathlink-chart"));
  const seconds = stamp => stamp * 1000;
  const unassigned = () => t("Nicht eindeutig zugeordnet");
  let data, selectedRange, request, before = null, activitySignature = "", activeWidth = 0;
  let selectorSignature = "", historySignature = "";

  function renderChart(completed) {
    if (!data) return;
    const windowValue = $("deathlink-window").value;
    const last = completed ? data.activity_end : Date.now() / 1000;
    const cutoff = last - (Number.parseInt(windowValue, 10) || 0) * 3600;
    const points = data.timeline.filter(point => windowValue === "all" || Date.parse(point.at) >= seconds(cutoff));
    const series = data.players.map(player => ({
      key: player.slot, label: player.slot, color: color(player.slot), step: true, get: point => point.counts[player.slot]
    }));
    const unresolved = data.timeline.at(-1)?.unassigned || 0;
    if (unresolved) series.push({
      key: null, label: unassigned(), color: "var(--muted)", step: true, get: point => point.unassigned
    });
    const observed = Math.max(1, unresolved, ...data.players.map(player => player.count));
    const maximum = observed <= 4 ? observed : Math.ceil(observed / 4) * 4;
    chart.update(points, series, {
      maximum, gaps: data.visual_gaps.map(gap => [seconds(gap.start), gap.end == null ? Infinity : seconds(gap.end)])
    });
    const notes = [data.gap_count && t("Schattierung markiert Aufzeichnungslücken."),
      data.timeline_sampled && t("Der Verlauf wird für die Anzeige verdichtet; die kumulierten Zähler bleiben exakt.")].filter(Boolean);
    $("deathlink-chart-note").hidden = !notes.length;
    set("deathlink-chart-note", notes.join(" · "));
  }

  function renderActivity() {
    const container = $("deathlink-activity");
    if (!data?.activity.length || !container.clientWidth) return;
    const first = data.activity_start, last = data.activity_end;
    const span = last - first;
    const columns = Math.max(4, Math.floor(activeWidth / 25));
    const signature = JSON.stringify([first, last, columns, $("live-time-scale").value, data.activity, data.visual_gaps, data.players.map(p => [p.slot, color(p.slot)])]);
    if (signature === activitySignature) return;
    activitySignature = signature;
    const focus = container.contains(document.activeElement) ? document.activeElement.dataset.marker : null;
    const scale = timeScale(first, last, data.visual_gaps.map(gap => [gap.start, gap.end ?? last]));
    const position = stamp => scale.position(stamp) * 100;
    const lanes = new Map(data.players.map(player => [player.slot, new Map()]));
    for (const mark of data.activity) {
      if (!lanes.has(mark.slot)) lanes.set(mark.slot, new Map());
      const cells = lanes.get(mark.slot);
      const column = Math.min(columns - 1, Math.floor(position(mark.start) / 100 * columns));
      const prev = cells.get(column);
      cells.set(column, prev ? { count: prev.count + mark.count, start: Math.min(prev.start, mark.start), end: Math.max(prev.end, mark.end) } : mark);
    }
    const axis = el("div", null, "deathlink-lane deathlink-axis");
    const ticks = el("div");
    const formatter = timeFormatter(seconds(first), seconds(last));
    const labelCount = span < 60 ? 1 : Math.max(2, Math.floor(activeWidth / 142));
    for (let index = 0; index < labelCount; index++) {
      const ratio = labelCount === 1 ? 0.5 : index / (labelCount - 1);
      const label = el("span", formatter.format(seconds(scale.timestamp(ratio))));
      label.style.left = ratio * 100 + "%";
      if (ratio === 0 || ratio === 1) label.dataset.edge = ratio === 0 ? "first" : "last";
      ticks.append(label);
    }
    axis.append(el("span"), ticks);
    const rows = [axis];
    let grouped = false;
    for (const [slot, cells] of lanes) {
      const lane = el("div", null, "deathlink-lane");
      const name = slot || unassigned();
      const label = el("span", name, "stat-slot");
      const rail = el("div", null, "deathlink-rail");
      lane.style.setProperty("--player", slot ? color(slot) : "var(--muted)");
      for (const gap of data.visual_gaps) {
        const a = Math.max(gap.start, first), b = Math.min(gap.end ?? last, last);
        if (b <= a) continue;
        const shade = el("span", null, "deathlink-gap");
        shade.style.left = position(a) + "%";
        shade.style.width = position(b) - position(a) + "%";
        rail.append(shade);
      }
      for (const cell of cells.values()) {
        const mark = el("button", cell.count > 1 ? number(cell.count) : "", "deathlink-marker");
        mark.type = "button";
        mark.dataset.marker = JSON.stringify([slot, cell.start]);
        mark.style.left = position(cell.start) + "%";
        mark.dataset.group = String(cell.count > 1);
        const description = name + " · " + date(seconds(cell.start)) + (cell.end !== cell.start ? " – " + date(seconds(cell.end)) : "")
          + " · " + t("{v0} DeathLinks", { v0: number(cell.count) });
        mark.setAttribute("aria-label", description);
        mark.title = description;
        mark.addEventListener("click", () => {
          $("deathlink-player").value = slot ? "slot:" + slot : "unassigned";
          selectedRange = cell;
          resetEvents();
          $("deathlink-player").focus({ preventScroll: true });
          $("live-deathlink-events").scrollIntoView({ block: "start" });
        });
        grouped ||= cell.count > 1;
        rail.append(mark);
      }
      lane.append(label, rail);
      rows.push(lane);
    }
    container.replaceChildren(...rows);
    if (focus !== null) [...container.querySelectorAll("[data-marker]")].find(node => node.dataset.marker === focus)?.focus({ preventScroll: true });
    $("deathlink-group-note").hidden = !grouped;
  }

  function eventNode(row) {
    const item = el("li");
    const heading = el("div", null, "deathlink-event-head");
    const name = el("strong", row.slot || row.source, "stat-slot");
    name.style.setProperty("--player", row.slot ? color(row.slot) : "var(--muted)");
    const stamp = el("time", date(seconds(row.observed_at)), "small muted");
    stamp.dateTime = new Date(seconds(row.observed_at)).toISOString();
    heading.append(name, stamp);
    const details = el("details");
    const summary = el("summary", row.cause || t("Ereignisdetails"));
    if (row.cause) summary.className = "deathlink-cause";
    details.append(summary);

    if (!row.slot) details.append(el("p", unassigned(), "small muted"));
    if (row.slot && row.source !== row.slot) details.append(el("p", t("Gemeldeter Auslöser") + " · " + row.source, "small muted"));
    details.append(el("p", t("Gemeldete Todeszeit") + " · " + date(seconds(row.death_time)), "small muted"));
    item.dataset.eventId = row.id;
    item.append(heading, details);
    return item;
  }

  function eventList(page, append = false) {
    const list = $("deathlink-history"), more = $("deathlink-more");
    if (!append) {
      const existing = new Map([...list.querySelectorAll("[data-event-id]")].map(node => [Number(node.dataset.eventId), node]));
      const seen = new Set(page.rows.map(row => row.id));
      for (const [id, node] of existing) {
        if (!seen.has(id) && !node.contains(document.activeElement)) node.remove();
      }
      page.rows.forEach((row, index) => {
        const node = existing.get(row.id) || eventNode(row);
        if (row.cause && !node.querySelector(".deathlink-cause")) {
          const label = node.querySelector("summary");
          label.textContent = row.cause;
          label.className = "deathlink-cause";
        }
        if (list.children[index] !== node) list.insertBefore(node, list.children[index] || null);
      });
      list.querySelector(".deathlink-empty")?.remove();
    } else list.append(...page.rows.map(eventNode));
    if (!list.children.length) list.append(el("li", data.total ? t("Für diese Auswahl sind keine DeathLinks aufgezeichnet.")
      : t("Noch keine DeathLinks beobachtet."), "deathlink-empty muted"));
    before = page.rows.at(-1)?.id ?? null;
    if (!page.more && document.activeElement === more) $("deathlink-player").focus({ preventScroll: true });
    more.hidden = !page.more;
  }

  async function loadEvents(append) {
    request?.abort();
    const controller = new AbortController();
    request = controller;
    const params = new URLSearchParams({ activity: "1" });
    const value = $("deathlink-player").value;
    if (value !== "all") params.set("slot", value === "unassigned" ? "" : value.slice(5));
    if (selectedRange) {
      params.set("start", selectedRange.start);
      params.set("end", selectedRange.end);
    }
    if (append && before != null) params.set("before", before);
    const status = $("deathlink-event-filter");
    const filterLabel = selectedRange ? date(seconds(selectedRange.start)) + (selectedRange.end === selectedRange.start ? ""
      : " – " + date(seconds(selectedRange.end))) + " · " + t("{v0} DeathLinks", { v0: number(selectedRange.count) }) : "";
    status.hidden = false;
    status.textContent = t("Ereignisse werden geladen …");
    try {
      const response = await fetch(root.dataset.url + "?" + params, {
        cache: "no-store", signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)])
      });
      if (!response.ok) throw new Error();
      const page = await response.json();
      if (request !== controller || controller.signal.aborted) return;
      eventList(page, append);
      status.textContent = filterLabel;
      status.hidden = !filterLabel;
    } catch (error) {
      if (!controller.signal.aborted) status.textContent = t("Ereignisse konnten nicht geladen werden.");
    } finally {
      if (request === controller) request = null;
    }
  }

  let paging = false;
  function resetEvents() {
    paging = false;
    before = null;
    $("deathlink-clear-filter").hidden = !selectedRange;
    $("deathlink-more").hidden = true;
    $("deathlink-history").replaceChildren();
    loadEvents(false);
  }

  function render(payload) {
    const completed = !!payload.completed;
    data = payload.deathlinks;
    if (!data || data.state === "race") {
      request?.abort();
      for (const id of ["deathlink-rank-content", "deathlink-trend", "deathlink-activity-panel", "live-deathlink-events", "deathlink-gaps"]) $(id).hidden = true;
      set("deathlink-status", payload.mixed_runs ? t("DeathLinks lassen sich nicht sicher einem einzelnen Durchlauf zuordnen.")
        : t("Im Race-Modus ist die DeathLink-Aufzeichnung deaktiviert."));
      return;
    }
    const unresolved = data.unresolved.reduce((sum, row) => sum + row.count, 0);
    const status = data.state === "completed" ? t("Aufzeichnung abgeschlossen.")
      : data.state === "recording" ? t("DeathLink-Aufzeichnung aktiv.")
        : t("DeathLink-Aufzeichnung derzeit nicht verbunden. Während dieser Zeit können Ereignisse fehlen.");
    set("deathlink-status", status);
    $("deathlink-rank-content").hidden = false;
    $("deathlink-trend").hidden = !data.timeline.length;
    $("deathlink-activity-panel").hidden = !data.activity.length;
    $("live-deathlink-events").hidden = false;
    set("deathlink-total", number(data.total));
    const best = Math.max(0, ...data.players.map(player => player.count));
    const leaders = data.players.filter(player => player.count === best && best > 0);
    set("deathlink-king", leaders.length ? leaders.map(row => row.slot).join(" · ") : "—");
    set("deathlink-king-detail", leaders.length ? number(best) + (leaders.length > 1 ? " · " + t("Gleichstand") : "") : "");
    const rows = data.players.map(row => ({ name: row.slot, total: row.count, segments: [{ count: row.count }] }));
    renderBars($("deathlink-ranking"), rows, best);
    $("deathlink-unresolved").hidden = !unresolved;
    set("deathlink-unresolved-count", number(unresolved));
    $("deathlink-unresolved-list").replaceChildren(...data.unresolved.map(row => el("li", row.source + " · " + number(row.count))));
    $("deathlink-gaps").hidden = !data.gaps.length;
    set("deathlink-gap-count", number(data.gap_count));
    $("deathlink-gap-list").replaceChildren(...data.gaps.map(gap => el("li", date(seconds(gap.start)) + " – "
      + (gap.end ? date(seconds(gap.end)) : t("bis jetzt")))));
    $("deathlink-window").onchange = () => renderChart(completed);
    renderChart(completed);

    const playerFilter = $("deathlink-player");
    const names = data.players.map(player => player.slot).sort((a, b) => a.localeCompare(b, window.HUB_I18N.locale));
    const signature = JSON.stringify([names, !!unresolved]);
    if (signature !== selectorSignature) {
      selectorSignature = signature;
      const options = [["all", t("Alle Spieler")], ...names.map(name => ["slot:" + name, name])];
      if (unresolved) options.push(["unassigned", unassigned()]);
      const selected = playerFilter.value;
      playerFilter.replaceChildren(...options.map(([value, name]) => {
        const option = el("option", name);
        option.value = value;
        return option;
      }));
      playerFilter.value = options.some(([value]) => value === selected) ? selected : "all";
    }
    if (payload.changedRoom) {
      request?.abort();
      playerFilter.value = "all";
      selectedRange = null;
      paging = false;
      $("deathlink-clear-filter").hidden = true;
      $("deathlink-event-filter").hidden = true;
      historySignature = "";
    }
    const nextHistory = JSON.stringify(data.observed_history);
    if (!request && !paging && !selectedRange && playerFilter.value === "all" && nextHistory !== historySignature) {
      eventList(data.observed_history);
      historySignature = nextHistory;
    }
    renderActivity();
  }

  $("live-time-scale").addEventListener("change", () => {
    chart.draw();
    renderActivity();
  });
  $("deathlink-player").addEventListener("change", () => {
    selectedRange = null;
    resetEvents();
  });
  $("deathlink-clear-filter").addEventListener("click", () => {
    selectedRange = null;
    $("deathlink-player").focus({ preventScroll: true });
    resetEvents();
  });
  $("deathlink-more").addEventListener("click", () => {
    if (request) return;
    paging = true;
    loadEvents(true);
  });
  new ResizeObserver(entries => {
    const width = entries[0].contentRect.width;
    if (!width) return;
    activeWidth = Math.max(1, width - (width < 560 ? 118 : 156));
    renderActivity();
  }).observe($("deathlink-activity"));
  document.addEventListener("hub:live-statistics", event => render(event.detail));
})();
