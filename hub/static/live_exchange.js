(() => {
  "use strict";
  const root = document.getElementById("live-dashboard");
  if (!root) return;

  const { $, t, el, set, number, percent, date, color, renderBars } = window.HUB_UI.statistics;
  const classes = new Map([
    ["progression", t("Progression")], ["useful", t("Useful")], ["filler", t("Filler")],
    ["trap", t("Trap")], ["unknown", t("Unbekannt")]
  ]);
  let state, selected, matrix, request, detailOffset = 0, selectedClass = "all";
  const total = counts => Object.values(counts || {}).reduce((sum, count) => sum + count, 0);

  function makeMatrix(names) {
    const table = el("table");
    table.style.setProperty("--matrix-columns", names.length + 1);
    const header = el("thead"), body = el("tbody"), footer = el("tfoot");
    const headings = el("tr"), totals = el("tr");
    const th = (label, scope, player = false) => {
      const node = el("th", label, player ? "stat-slot" : null);
      node.scope = scope;
      if (player) node.style.setProperty("--player", color(label));
      return node;
    };
    headings.append(th(t("Finder") + " ↓", "col"));
    totals.append(th(t("Summe"), "row"));
    const cells = new Map(), rowTotals = new Map(), colTotals = new Map();
    for (const finder of names) {
      headings.append(th(finder, "col", true));
      const row = el("tr");
      row.append(th(finder, "row", true));
      const buttons = new Map();
      for (const recipient of names) {
        const cell = el("td"), button = el("button");
        button.type = "button";
        button.dataset.self = String(finder === recipient);
        button.setAttribute("aria-controls", "live-item-detail");
        button.setAttribute("aria-pressed", "false");
        button.addEventListener("click", () => select(finder, recipient, button));
        cell.append(button);
        row.append(cell);
        buttons.set(recipient, button);
      }
      cells.set(finder, buttons);
      const rowTotal = el("td"), colTotal = el("td");
      row.append(rowTotal);
      totals.append(colTotal);
      rowTotals.set(finder, rowTotal);
      colTotals.set(finder, colTotal);
      body.append(row);
    }
    const grand = el("td");
    headings.append(th(t("Summe"), "col"));
    totals.append(grand);
    header.append(headings);
    footer.append(totals);
    table.append(header, body, footer);
    $("live-matrix").replaceChildren(table);
    return { table, names, cells, rowTotals, colTotals, grand };
  }

  function renderMatrix() {
    if (!state?.exchange) return;
    const names = state.overview.players.map(player => player.name);
    if (!matrix || JSON.stringify(names) !== JSON.stringify(matrix.names)) matrix = makeMatrix(names);
    for (const head of matrix.table.querySelectorAll("th.stat-slot")) head.style.setProperty("--player", color(head.textContent));
    const edges = new Map(names.map(name => [name, new Map()]));
    for (const edge of state.exchange.edges) edges.get(edge.finder)?.set(edge.recipient, edge.counts);
    const maximum = state.exchange.edges.reduce((n, edge) => edge.finder === edge.recipient ? n : Math.max(n, total(edge.counts)), 0);
    const columns = new Map(names.map(name => [name, 0]));
    let sum = 0;
    for (const finder of names) {
      let rowSum = 0;
      for (const recipient of names) {
        const counts = edges.get(finder).get(recipient);
        const count = selectedClass === "all" ? total(counts) : counts?.[selectedClass] || 0;
        const button = matrix.cells.get(finder).get(recipient);
        const label = t("{v0} → {v1}: {v2} zugeordnete Empfangsmeldungen", { v0: finder, v1: recipient, v2: number(count) });
        if (button.textContent !== number(count)) button.textContent = number(count);
        button.title = label;
        button.setAttribute("aria-label", label);
        button.style.setProperty("--heat", count ? 18 + count / (maximum || 1) * 55 + "%" : "0%");
        rowSum += count;
        columns.set(recipient, columns.get(recipient) + count);
      }
      matrix.rowTotals.get(finder).textContent = number(rowSum);
      sum += rowSum;
    }
    for (const [recipient, count] of columns) matrix.colTotals.get(recipient).textContent = number(count);
    matrix.grand.textContent = number(sum);
    set("live-heat-max", number(maximum));
  }

  function renderItemBars() {
    if (!state?.exchange) return;
    const sent = $("live-item-direction").value === "sent";
    const rows = new Map(state.overview.players.map(player => [player.name, {}]));
    for (const edge of state.exchange.edges) {
      if (edge.finder === edge.recipient) continue;
      const row = rows.get(sent ? edge.finder : edge.recipient);
      if (!row) continue;
      for (const [kind, count] of Object.entries(edge.counts)) row[kind] = (row[kind] || 0) + count;
    }
    const values = [...rows].map(([name, counts]) => ({
      name, total: total(counts),
      description: [...classes].map(([kind, label]) => label + " " + number(counts[kind] || 0)).join(" · "),
      segments: [...classes.keys()].map(kind => ({ kind, count: counts[kind] || 0 }))
    }));
    renderBars($("live-item-bars"), values, Math.max(0, ...values.map(row => row.total)));
  }

  function select(finder, recipient, button) {
    request?.abort();
    selected?.button.setAttribute("aria-pressed", "false");
    selected = { finder, recipient, button };
    button.setAttribute("aria-pressed", "true");
    detailOffset = 0;
    $("live-item-list").replaceChildren();
    set("live-item-title", finder + " → " + recipient);
    $("live-item-detail").hidden = false;
    $("live-item-title").focus({ preventScroll: true });
    $("live-item-detail").scrollIntoView({ block: "nearest" });
    loadDetails();
  }

  function closeDetails(restore = false) {
    request?.abort();
    selected?.button.setAttribute("aria-pressed", "false");
    if (restore) selected?.button.focus({ preventScroll: true });
    selected = null;
    $("live-item-detail").hidden = true;
  }

  async function loadDetails() {
    if (!selected) return;
    const { finder, recipient } = selected;
    const controller = new AbortController();
    request = controller;
    const params = new URLSearchParams({ detail: "items", finder, recipient, class: selectedClass, offset: detailOffset });
    set("live-item-status", t("Sendungen werden geladen …"));
    $("live-item-more").setAttribute("aria-busy", "true");
    try {
      const response = await fetch(root.dataset.url + "?" + params, {
        cache: "no-store", signal: AbortSignal.any([controller.signal, AbortSignal.timeout(10000)])
      });
      if (!response.ok) throw new Error();
      const page = await response.json();
      if (request !== controller || controller.signal.aborted) return;
      const items = page.rows.map(row => {
        const item = el("li");
        const label = el("strong", row.name);
        const kind = el("span", classes.get(row.kind), "stat-class-tag");
        kind.dataset.class = row.kind;
        const sources = row.sources.map(source => source === "console" ? t("Konsolenjournal") : t("Tracker-Empfang"));
        item.append(label, kind, el("small", date(row.at) + " · " + sources.join(" + "), "muted"));
        return item;
      });
      $("live-item-list").append(...items);
      detailOffset += items.length;
      const more = $("live-item-more");
      if (detailOffset >= page.total && document.activeElement === more) $("live-item-title").focus({ preventScroll: true });
      more.hidden = detailOffset >= page.total;
      set("live-item-status", page.total ? t("{v0} beobachtete Sendungen", { v0: number(page.total) })
        : t("Für diese Auswahl sind keine Sendungen aufgezeichnet."));
    } catch (error) {
      if (!controller.signal.aborted) set("live-item-status", t("Sendungen konnten nicht geladen werden."));
    } finally {
      if (request === controller) {
        request = null;
        $("live-item-more").removeAttribute("aria-busy");
      }
    }
  }

  $("live-item-more").addEventListener("click", () => { if (!request) loadDetails(); });
  $("live-item-close").addEventListener("click", () => closeDetails(true));
  $("live-item-class").addEventListener("change", () => {
    selectedClass = $("live-item-class").value;
    closeDetails();
    renderMatrix();
  });
  $("live-item-direction").addEventListener("change", renderItemBars);
  document.addEventListener("hub:live-statistics", event => {
    state = event.detail;
    if (state.changedRoom || !state.exchange) closeDetails();
    $("live-exchange").hidden = !state.exchange;
    $("live-interaction-notice").hidden = !!state.exchange;
    if (!state.exchange) {
      set("live-interaction-notice", state.mixed_runs ? t("Die Sendungen lassen sich nicht sicher einem einzelnen Durchlauf zuordnen.")
        : state.race ? t("Race-Modus: Empfangsdetails und Beziehungen sind ausgeblendet.")
          : t("Keine verlässlich zugeordneten Empfangsdaten verfügbar."));
      return;
    }
    const { exchange, duo } = state;
    set("live-cross-share", percent(exchange.attributed ? exchange.foreign / exchange.attributed * 100 : null));
    set("live-cross-detail", number(exchange.foreign) + " / " + number(exchange.attributed) + " " + t("zugeordnete Sendungen"));
    set("live-progression-sends", number(exchange.progression));
    set("live-duo", duo?.winners.length ? duo.winners.map(names => names.join(" & ")).join(" · ") : "—");
    set("live-duo-detail", duo?.winners.length ? t("{v0} beobachtete Sendungen", { v0: number(duo.value) })
      + (duo.winners.length > 1 ? " · " + t("Gleichstand") : "") : "");
    renderMatrix();
    renderItemBars();
  });
})();
