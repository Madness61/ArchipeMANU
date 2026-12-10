// Small progressive enhancements; every page works without JS except the name pickers.
(function () {
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const showArtworkFallback = image => {
    image.hidden = true;
    image.closest(".game-art")?.classList.remove("has-artwork");
  };
  document.addEventListener("error", event => {
    if (event.target instanceof HTMLImageElement && event.target.classList.contains("game-art-image")) showArtworkFallback(event.target);
  }, true);
  $$(".game-art-image").forEach(image => {
    if (image.complete && !image.naturalWidth) showArtworkFallback(image);
  });
  // Never replace a page with an English 401 or silently discard an open composer.
  window.HUB_AUTH_REQUIRED = loginUrl => {
    const notice=document.getElementById('auth-required'),link=document.getElementById('auth-required-link');
    if(!notice||!link)return;
    const target=new URL(loginUrl||'/login',location.origin);
    if(target.origin!==location.origin||target.pathname!=='/login')return;
    link.href=target.href;notice.classList.add('flash','warn');notice.hidden=false;
  };

  // One navigation drawer on small screens, with keyboard focus containment.
  const menuToggle = document.getElementById("menu-toggle");
  const menuPanel = document.getElementById("sidebar-body");
  const scrim = document.getElementById("nav-scrim");
  const main = document.getElementById("main-content");
  const mobile = matchMedia("(max-width: 900px)");
  const setMenu = (open, restore = false) => {
    if (!menuToggle) return;
    const active = open && mobile.matches;
    document.body.classList.toggle("menu-open", active);
    menuToggle.setAttribute("aria-expanded", String(active));
    menuToggle.setAttribute("aria-label", active ? window.HUB_I18N.t("Menü schließen") : window.HUB_I18N.t("Menü öffnen"));
    menuToggle.querySelector("use").setAttribute("href", menuToggle.querySelector("use").getAttribute("href").replace(/#[^#]+$/, active ? "#close" : "#menu"));
    scrim.hidden = !active;
    main.inert = active;
    if (restore) menuToggle.focus();
  };
  menuToggle?.addEventListener("click", () => setMenu(menuToggle.getAttribute("aria-expanded") !== "true"));
  scrim?.addEventListener("click", () => setMenu(false, true));
  mobile.addEventListener("change", () => setMenu(false));
  document.addEventListener("keydown", event => {
    if (!document.body.classList.contains("menu-open")) return;
    if (event.key === "Escape") { event.preventDefault(); setMenu(false, true); }
    if (event.key !== "Tab") return;
    const controls = $$("a[href],button,input:not([type=hidden])", document.querySelector("header.top")).filter(n => n.getClientRects().length && !n.disabled);
    if (event.shiftKey && document.activeElement === controls[0]) { event.preventDefault(); controls.at(-1).focus(); }
    else if (!event.shiftKey && document.activeElement === controls.at(-1)) { event.preventDefault(); controls[0].focus(); }
  });
  document.addEventListener("click", event => {
    if (event.target.closest("#sidebar-body a") && mobile.matches) setMenu(false);
  });

  const templateLibrary = document.querySelector("[data-template-library]");
  if (templateLibrary?.querySelector("[data-template-query]")) {
    const query = templateLibrary.querySelector("[data-template-query]");
    const scope = templateLibrary.querySelector("[data-template-scope]");
    const filter = () => {
      const term = query.value.trim().toLocaleLowerCase(window.HUB_I18N.locale);
      let count = 0;
      $$("[data-template-group]", templateLibrary).forEach(group => {
        let visible = 0;
        $$("[data-template-row]", group).forEach(row => {
          const matchesScope = scope.value === "all" ||
            (scope.value === "mine" ? row.dataset.templateMine : row.dataset.templateShared) === "1";
          row.hidden = !matchesScope || !row.dataset.templateSearch.toLocaleLowerCase(window.HUB_I18N.locale).includes(term);
          if (!row.hidden) visible++;
        });
        group.hidden = !visible;
        count += visible;
      });
      templateLibrary.querySelector("[data-template-empty]").hidden = count > 0;
    };
    query.addEventListener("input", filter);
    scope.addEventListener("change", filter);
    filter();
  }

  // All cards are present so filtering never reloads the page or loses input focus.
  const chooseGame = document.getElementById("add-game");
  const updateGamePreview = () => {
    if (!chooseGame) return;
    const selected = chooseGame.selectedOptions[0];
    const title = document.querySelector("[data-chosen-game-name]");
    if (title) title.textContent = chooseGame.value ? selected.textContent : window.HUB_I18N.t("Welche Welt wird deine?");
    const art = document.querySelector(".selection-art .game-art");
    const chosenArt = $$("[data-choose-game]").find(button => button.dataset.chooseGame === chooseGame.value)?.querySelector(".game-art");
    if (art && chosenArt) art.replaceWith(chosenArt.cloneNode(true));
    else if (art) {
      art.querySelector(".game-art-image")?.remove();
      art.classList.remove("has-artwork");
      if (selected?.dataset.hue) art.style.setProperty("--game-hue", selected.dataset.hue);
    }
    document.querySelectorAll("[data-choose-game]").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.chooseGame === chooseGame.value)));
  };
  chooseGame?.addEventListener("change", updateGamePreview);
  document.querySelectorAll("[data-choose-game]").forEach(button => button.addEventListener("click", () => {
    chooseGame.value = button.dataset.chooseGame;
    chooseGame.dispatchEvent(new Event("change", {bubbles:true}));
    button.closest("details").open = false;
    chooseGame.focus();
  }));
  document.querySelector("[data-game-search]")?.addEventListener("input", event => {
    let count = 0;
    document.querySelectorAll("[data-choose-game]").forEach(button => {
      button.hidden = !button.textContent.toLowerCase().includes(event.target.value.toLowerCase().trim());
      if (!button.hidden) count++;
    });
    document.querySelector("[data-game-empty]").hidden = count > 0;
  });
  updateGamePreview();
  const libraryFilters = document.getElementById("library-filters");
  if (libraryFilters) {
    const cards = $$("[data-library-game]").map(card => ({
      card, search: (card.dataset.search+' '+[...card.querySelectorAll('.genre-tags .chip')].map(node=>node.textContent).join(' ')).toLocaleLowerCase(window.HUB_I18N.locale), kind: card.dataset.kind,
      state: card.dataset.state, genres: JSON.parse(card.dataset.genres), setup: card.dataset.setup,
      favorite: card.dataset.favorite === '1', recent: card.dataset.recent === '1', played: card.dataset.played === '1',
    }));
    const fields = ["q", "kind", "state", "genre", "setup", "collection"];
    const filter = (updateUrl = true) => {
      const values = Object.fromEntries(fields.map(name => [name, libraryFilters.elements[name].value]));
      const query = values.q.trim().toLowerCase();
      let count = 0;
      cards.forEach(item => {
        const visible = item.search.includes(query)
          && (values.kind === "all" || values.kind === item.kind)
          && (values.state === "all" || values.state === item.state || (values.state === "unloaded" && item.state !== "loaded"))
          && (values.genre === "all" || item.genres.includes(values.genre))
          && (values.setup === "all" || values.setup === item.setup)
          && (values.collection === "all" || item[({favorites:'favorite'})[values.collection] || values.collection]);
        item.card.hidden = !visible;
        if (visible) count++;
      });
      document.getElementById("library-count").textContent = window.HUB_I18N.t('{v0} von {v1} Spielen',{v0:count.toLocaleString(window.HUB_I18N.locale),v1:cards.length.toLocaleString(window.HUB_I18N.locale)});
      document.getElementById("library-empty").hidden = count > 0;
      libraryFilters.querySelectorAll('[data-library-collection]').forEach(link => {
        if (link.dataset.libraryCollection === values.collection) link.setAttribute('aria-current', 'true');
        else link.removeAttribute('aria-current');
      });
      if (updateUrl) {
        const url = new URL(location.href);
        fields.forEach(name => {
          if (!values[name] || values[name] === "all") url.searchParams.delete(name);
          else url.searchParams.set(name, values[name]);
        });
        history.replaceState(null, "", url);
      }
    };
    libraryFilters.querySelectorAll('[data-library-collection]').forEach(link => link.addEventListener('click', event => {
      event.preventDefault();
      libraryFilters.elements.collection.value = link.dataset.libraryCollection;
      filter();
    }));
    libraryFilters.addEventListener("input", () => filter());
    libraryFilters.addEventListener("change", () => filter());
    libraryFilters.addEventListener("submit", event => { event.preventDefault(); filter(); });
    $$("[data-filter-reset]").forEach(link => link.addEventListener("click", event => {
      event.preventDefault();
      fields.forEach(name => { libraryFilters.elements[name].value = name === "q" ? "" : "all"; });
      filter();
      libraryFilters.elements.q.focus();
    }));
    window.addEventListener("popstate", () => {
      const params = new URL(location.href).searchParams;
      fields.forEach(name => {
        let value = params.get(name) || (name === "q" ? "" : "all");
        if (name === "state") value = ({ready: "loaded", pending: "unloaded"})[value] || value;
        libraryFilters.elements[name].value = value;
      });
      filter(false);
    });
    libraryFilters.querySelector("[data-filter-submit]").hidden = true;
    filter(false);
  }

  document.addEventListener("click", async event => {
    const button = event.target.closest("[data-copy]");
    if (!button) return;
    const target = document.querySelector(button.dataset.copy);
    if (!target) return;
    const value = target.value ?? target.textContent.trim();
    let copied = false;
    if (navigator.clipboard) {
      try { await navigator.clipboard.writeText(value); copied = true; } catch {}
    }
    if (!copied) {
      const field = document.createElement('textarea');
      field.value = value; field.readOnly = true;
      field.style.position = 'fixed'; field.style.opacity = '0';
      document.body.append(field); field.select();
      try { copied = document.execCommand('copy'); } catch {}
      field.remove(); button.focus({preventScroll:true});
    }
    if (copied) button.textContent = window.HUB_I18N.t("Kopiert");
    else button.title = value;
  });

  // Confirm dialogs for destructive forms.
  document.addEventListener("submit", event => {
    const form = event.target.closest("form[data-confirm]");
    if (form && !confirm(form.dataset.confirm)) event.preventDefault();
  });

  // Refresh lobby status without throwing away an open YAML or hosting draft.
  let sessionRefreshing = false;
  document.addEventListener("input", event => {
    const form = event.target.closest("form[data-preserve-draft]");
    if (form) form.dataset.dirty = "1";
  });
  document.addEventListener("change", event => {
    const form = event.target.closest("form[data-preserve-draft]");
    if (form) form.dataset.dirty = "1";
  });
  document.addEventListener("click", async event => {
    const button = event.target.closest("[data-session-refresh]");
    if (!button) return;
    event.preventDefault();
    if (sessionRefreshing) return;
    sessionRefreshing = true;
    const status = document.getElementById("session-refresh-status");
    const participants = document.getElementById("participants-section");
    status.textContent = window.HUB_I18N.t("Teilnehmer und generierte Runden werden aktualisiert …");
    participants?.setAttribute("aria-busy", "true");
    button.setAttribute("aria-disabled", "true");
    try {
      const response = await fetch(button.href, {cache: "no-store", headers: {"Accept": "text/html"}});
      if (!response.ok) throw new Error(window.HUB_I18N.t("Refresh failed"));
      const page = new DOMParser().parseFromString(await response.text(), "text/html");
      if (!page.getElementById("round-center") && !page.getElementById("participants-section")) throw new Error(window.HUB_I18N.t("Session unavailable"));
      const drafts = $$("form[data-preserve-draft][data-dirty='1']").map(form => ({
        id: form.id,
        fields: $$("input,select,textarea", form).filter(field => field.name !== "_csrf").map(field => ({
          name: field.name, value: field.value, checked: field.checked,
        })),
      }));
      const currentRound = document.getElementById("round-center"), nextRound = page.getElementById("round-center");
      if (currentRound && nextRound && (currentRound.dataset.phase !== nextRound.dataset.phase || currentRound.dataset.buildStatus !== nextRound.dataset.buildStatus)) {
        if (drafts.length) {
          status.textContent = window.HUB_I18N.t("Der Rundenstatus hat sich geändert. Deine Eingaben bleiben hier erhalten. Öffne die Runde erneut, um den neuen Stand zu sehen.");
          return;
        }
        history.replaceState(null, "", response.url);
        location.reload();
        return;
      }
      if (currentRound && nextRound) Object.assign(currentRound.dataset, nextRound.dataset);
      $$("[data-refresh-fragment], #main-navigation").forEach(fragment => {
        const updated = page.getElementById(fragment.id);
        if (updated) fragment.replaceWith(updated);
      });
      drafts.forEach(draft => {
        const form = document.getElementById(draft.id);
        if (!form) return;
        form.dataset.dirty = "1";
        draft.fields.forEach(saved => {
          const field = form.elements.namedItem(saved.name);
          if (field) { field.value = saved.value; if (typeof saved.checked === "boolean") field.checked = saved.checked; }
        });
      });
      status.textContent = window.HUB_I18N.t("Teilnehmer und generierte Runden wurden aktualisiert.");
    } catch {
      status.textContent = window.HUB_I18N.t("Aktualisierung fehlgeschlagen. Bitte erneut versuchen oder neu anmelden. Deine Eingaben bleiben erhalten.");
    } finally {
      document.getElementById("participants-section")?.removeAttribute("aria-busy");
      document.querySelectorAll("[data-session-refresh]").forEach(link => link.removeAttribute("aria-disabled"));
      sessionRefreshing = false;
    }
  });

  function revealDetails() {
    const target = document.getElementById(location.hash.slice(1));
    if (target?.matches('details')) target.open = true;
  }
  window.addEventListener('hashchange', revealDetails);
  revealDetails();
  if (document.getElementById('round-center')?.dataset.phase === 'preparation') {
    setInterval(() => {
      if (!document.hidden && !sessionRefreshing) document.querySelector('[data-session-refresh]')?.click();
    }, 8000);
  }

  // Fetch a progression item's exact checks only after an explicit reveal.
  $$("details[data-progression-url]").forEach((details) => {
    let loaded = false;
    let loading = false;
    details.addEventListener("toggle", async () => {
      if (!details.open || loaded || loading) return;
      const target = details.querySelector(".progression-world");
      const fallback = details.querySelector(".progression-fallback");
      loading = true;
      target.textContent = window.HUB_I18N.t("Fundorte werden geladen …");
      try {
        const response = await fetch(details.dataset.progressionUrl, { headers: { "Accept": "application/json" }, cache: "no-store" });
        if (!response.ok) throw new Error(window.HUB_I18N.t("Reveal failed"));
        const data = await response.json();
        const list = document.createElement("ul");
        data.worlds.forEach((world) => {
          world.locations.forEach((location) => {
            const item = document.createElement("li");
            item.textContent = `${location.name} — ${world.name} · ${world.game}`;
            list.append(item);
          });
        });
        target.replaceChildren(list);
        fallback.hidden = true;
        loaded = true;
      } catch {
        target.textContent = window.HUB_I18N.t("Fundorte konnten nicht geladen werden. Erneut aufklappen oder den Link unten verwenden.");
      } finally {
        loading = false;
      }
    });
  });

  // Range slider <-> number field.
  $$("input[type=range][data-sync]").forEach((slider) => {
    const field = document.getElementById(slider.dataset.sync);
    slider.addEventListener("input", () => { field.value = slider.value; });
    field.addEventListener("input", () => { if (/^-?\d+$/.test(field.value)) slider.value = field.value; });
  });
  $$("select[data-set]").forEach((sel) => sel.addEventListener("change", () => {
    if (!sel.value) return;
    const field = document.getElementById(sel.dataset.set);
    field.value = sel.value;
    field.dispatchEvent(new Event("input", {bubbles: true}));
    sel.value = "";
  }));

  // Session page: template dropdowns depend on the chosen game.
  const templatesFor = async slug => {
    const response = await fetch(window.HUB_TEMPLATES_URL.replace("__SLUG__", encodeURIComponent(slug)));
    if (!response.ok) throw new Error();
    return response.json();
  };
  const label = t => t.name + (t.ref === 'default' ? '' : ' · ' + (t.is_default ? window.HUB_I18N.t('Gruppen-Standard') : t.source))
    + (t.summary?.length ? window.HUB_I18N.t(' · {v0} Änderungen',{v0:t.summary.length.toLocaleString(window.HUB_I18N.locale)}) : "");
  const templateOption = (t) => {
    const option = new Option(label(t) + (t.compatible === false ? window.HUB_I18N.t(' (inkompatibel)') : ""), t.ref);
    option.disabled = t.compatible === false;
    return option;
  };

  const addGame = document.getElementById("add-game");
  const addRef = document.getElementById("add-ref");
  if (addGame && addRef) {
    let templateRequest = 0;
    let currentTemplates = null;
    const explainTemplate = () => {
      const list = currentTemplates || window.HUB_SELECTION_TEMPLATES || [];
      const selected = list.find(t => t.ref === addRef.value);
      const compare = document.querySelector("[data-lobby-template-compare]");
      if (compare) {
        compare.hidden = !addGame.value;
        if (addGame.value) {
          const href = new URL(compare.dataset.compareUrl.replace("_game_", encodeURIComponent(addGame.value)), location.origin);
          href.searchParams.set("right", selected?.compatible ? selected.ref : "group");
          compare.href = href.href;
        }
      }
      const target = document.getElementById("template-explanation");
      if (!target) return;
      const baseButton = document.getElementById("use-base-values");
      baseButton.textContent = selected && selected.ref !== "default" ? window.HUB_I18N.t("Vorlage übernehmen") : window.HUB_I18N.t("Standardwerte übernehmen");
      if (!selected) {
        target.textContent = addGame.value ? window.HUB_I18N.t("Die Standardauswahl wird beim Übernehmen geprüft.") : window.HUB_I18N.t("Wähle ein Spiel, um seine Grundeinstellungen zu sehen.");
        return;
      }
      const title = document.createElement("strong");
      title.textContent = selected.name;
      const description = document.createElement("p");
      description.className = "small";
      description.textContent = selected.ref==='default'?window.HUB_I18N.t(selected.description):selected.description;
      target.replaceChildren(title, description);
      if (selected.summary?.length) {
        const heading = document.createElement("p");
        heading.className = "small muted";
        heading.textContent = window.HUB_I18N.t('{v0} Abweichungen vom Spiel-Standard:',{v0:selected.summary.length.toLocaleString(window.HUB_I18N.locale)});
        const summary = document.createElement("ul");
        summary.className = "summary";
        selected.summary.slice(0, 6).forEach(([name, value]) => {
          const item = document.createElement("li");
          item.textContent = `${name}: ${value}`;
          summary.append(item);
        });
        target.append(heading, summary);
        if (selected.summary.length > 6) {
          const more = document.createElement("p");
          more.className = "small muted";
          more.textContent = window.HUB_I18N.t("Weitere Werte siehst du unter „Einstellungen anpassen“.");
          target.append(more);
        }
      }
    };
    addGame.addEventListener("change", () => {
      const currentRequest = ++templateRequest;
      const slug = addGame.value;
      const editor = document.getElementById("selection-editor");
      if (editor) editor.hidden = true;
      currentTemplates = [];
      const warning = document.getElementById("template-default-warning");
      if (warning) warning.hidden = true;
      addRef.replaceChildren(new Option(slug ? window.HUB_I18N.t("Vorlagen werden geladen …") : window.HUB_I18N.t("Spiel wählen …"), ""));
      explainTemplate();
      if (!slug) return;
      templatesFor(slug).then((list) => {
        if (currentRequest === templateRequest && addGame.value === slug) {
          const standard = list.find(t => t.preselected);
          const saved = slug === addRef.dataset.savedGame && list.find(t => t.ref === addRef.dataset.savedRef);
          addRef.replaceChildren(...list.map(templateOption));
          if (saved) {
            addRef.value = saved.ref;
            addRef.selectedOptions[0].disabled = false;
          } else if (slug === addRef.dataset.savedGame && addRef.dataset.savedRef) {
            const option = new Option(window.HUB_I18N.t("Gespeicherte Vorlage"), addRef.dataset.savedRef);
            addRef.add(option);
            addRef.value = option.value;
          } else if (standard) {
            addRef.value = standard.ref;
          }
          if (warning) {
            warning.textContent = standard?.group_warning || "";
            warning.hidden = !warning.textContent;
          }
          currentTemplates = list;
          explainTemplate();
        }
      }).catch(() => {
        if (currentRequest !== templateRequest) return;
        addRef.replaceChildren(new Option(window.HUB_I18N.t("Vorlagen konnten nicht geladen werden."), ""));
        if (warning) {
          warning.textContent = window.HUB_I18N.t("Vorlagen konnten nicht geladen werden. Die Auswahl funktioniert auch mit dem Gruppen-Standard.");
          warning.hidden = false;
        }
      });
    });
    addRef.addEventListener("change", () => {
      const editor = document.getElementById("selection-editor");
      if (editor) editor.hidden = true;
      explainTemplate();
    });
  }

  document.addEventListener("focusin", event => {
    const sel = event.target.closest("select.entry-ref");
    if (!sel || sel.dataset.loaded) return;
    sel.dataset.loaded = "1";
    templatesFor(sel.dataset.game).then(list => {
      list.forEach(t => { if (t.ref !== sel.dataset.current) sel.add(templateOption(t)); });
    }).catch(() => { delete sel.dataset.loaded; });
  });

  document.getElementById('generate-round')?.addEventListener('submit', event => {
    if (event.defaultPrevented) return;
    event.target.setAttribute('aria-busy', 'true');
    const button = event.target.querySelector('button');
    button.disabled = true;
    button.textContent = window.HUB_I18N.t('Seed wird generiert …');
  });

  // Poll while something runs on the server, then reload.
  const activeJob = status => ["queued", "running", "cancelling"].includes(status);
  const poll = (el, url, update) => {
    if (!el || !activeJob(el.dataset.status)) return;
    const interval = update ? 2000 : 3000;
    const tick = () => fetch(url, {cache:'no-store'}).then(async r => {
      const data = await r.json();
      if (r.status === 401) { window.HUB_AUTH_REQUIRED?.(data.login_url); return null; }
      if (!r.ok) throw new Error();
      return data;
    }).then(d => {
      if (!d) return;
      if (!activeJob(d.status)) {
        if (d.status === 'succeeded' && el.dataset.successUrl) history.replaceState(null, '', el.dataset.successUrl);
        location.reload();
      } else {
        update?.(d);
        setTimeout(tick, interval);
      }
    }).catch(() => setTimeout(tick, 5000));
    setTimeout(tick, interval);
  };
  const gen = document.getElementById("gen");
  if (gen && activeJob(gen.dataset.status)) {
    const timeLabel = gen.querySelector('[data-generation-elapsed]');
    const localDate = new Intl.DateTimeFormat(window.HUB_I18N.locale, {dateStyle: 'short', timeStyle: 'short'});
    let elapsed = gen.dataset.elapsed === '' ? null : Number(gen.dataset.elapsed);
    let received = performance.now();
    const showElapsed = () => {
      if (elapsed === null) return;
      const seconds = elapsed + Math.floor((performance.now() - received) / 1000);
      timeLabel.textContent = [Math.floor(seconds / 60), seconds % 60].map(n => String(n).padStart(2, '0')).join(':');
    };
    const updateText = (selector, value) => {
      const node = gen.querySelector(selector);
      if (node.textContent !== value) node.textContent = value;
      return node;
    };
    setInterval(showElapsed, 1000);
    poll(gen, gen.dataset.statusUrl, state => {
      gen.dataset.status = state.status;
      updateText('[data-generation-label]', state.label);
      const cancel = gen.querySelector('[data-generation-cancel]');
      if (state.status === 'cancelling' && cancel) cancel.hidden = true;
      if (state.started_at) updateText('[data-generation-start]', localDate.format(new Date(state.started_at)));
      elapsed = state.elapsed;
      received = performance.now();
      showElapsed();
      const activity = state.activity_at ? state.activity + ' · ' + localDate.format(new Date(state.activity_at)) : '';
      updateText('[data-generation-activity]', activity).hidden = !activity;
      updateText('[data-generation-reason]', state.reason).hidden = !state.reason;
      const list = gen.querySelector('[data-generation-log]');
      if (list && JSON.stringify(state.diagnostics) !== list.dataset.revision) {
        list.dataset.revision = JSON.stringify(state.diagnostics);
        list.replaceChildren(...state.diagnostics.map(({message, error}) => {
          const item = document.createElement('li');
          item.textContent = message;
          if (error) item.className = 'err';
          return item;
        }));
        gen.querySelector('[data-generation-empty]').hidden = state.diagnostics.length > 0;
      }
    });
  }
  const ext = document.getElementById("extract-status");
  poll(ext, ext?.dataset.url);
  const worldExtract = document.getElementById("world-extract-status");
  if (!ext) poll(worldExtract, worldExtract?.dataset.url);
})();
