(() => {
  const all = (root, selector) => Array.from(root.querySelectorAll(selector));
  const {t, locale} = window.HUB_I18N;
  const normalized = value => value.trim().toLocaleLowerCase(locale);
  const fields = node => all(node, "input[name], textarea[name], select[name]").filter(field => field.type !== "hidden" && !field.name.startsWith("_"));
  const checkbox = field => field.type === "checkbox";
  const valueOf = field => checkbox(field) ? field.checked : field.value;
  const valuesOf = inputs => JSON.stringify(inputs.map(valueOf));
  const optionInputs = option => fields(option).filter(field => !field.name.startsWith("y.") ||
    option.querySelector("input[name^='m.']")?.checked);
  const shownValue = (option, fallback) => {
    const raw = option.querySelector("input[name^='m.']");
    const inputs = all(option, "[name^='o.']");
    if (raw?.checked || raw?.type === "hidden") return t("Komplexer Wert");
    if (inputs.length === 0) return fallback;
    if (inputs.length > 1 || inputs[0].closest(".checks")) {
      return inputs.filter(input => input.checked).map(input => input.value).join(", ") || "–";
    }
    const input = inputs[0];
    if (checkbox(input)) return input.checked ? t("an") : t("aus");
    if (input.tagName === "SELECT") return input.selectedOptions[0]?.textContent.trim() || "–";
    return input.value.trim().replaceAll("\n", ", ") || "–";
  };

  all(document, "[data-template-comparison]").forEach(form => {
    const filters = form.querySelector(".comparison-filters");
    if (!filters) return;
    const query = form.querySelector("[data-comparison-query]");
    const explicit = form.querySelector("[data-comparison-explicit]");
    const empty = form.querySelector("[data-comparison-empty]");
    const table = form.querySelector("table");
    const rows = all(table, "[data-comparison-row]");
    const filter = () => {
      const term = normalized(query.value);
      rows.forEach(row => {
        const selected = row.querySelector("input[name='pick']")?.checked;
        row.hidden = !selected && ((!explicit?.checked && row.hasAttribute("data-comparison-equal")) ||
          !normalized(row.dataset.comparisonSearch).includes(term));
      });
      table.hidden = rows.every(row => row.hidden);
      empty.hidden = !table.hidden;
    };
    filters.hidden = false;
    query.addEventListener("input", filter);
    form.addEventListener("change", filter);
    filter();
  });

  function structuredList(container, requestNames) {
    const search = container.querySelector(".name-picker");
    const list = container.querySelector("[data-option-list]");
    const message = container.querySelector("[data-list-message]");
    const source = document.getElementById(search.dataset.target);
    const kind = container.dataset.kind;
    const suggestions = document.createElement("datalist");
    suggestions.id = source.id + "-names";
    search.setAttribute("list", suggestions.id);
    search.after(suggestions);
    const entries = () => source.value.split("\n").filter(line => line.trim());
    const setEntries = next => {
      source.value = next.join("\n");
      source.dispatchEvent(new Event("input", {bubbles: true}));
    };
    const render = () => {
      list.replaceChildren(...entries().map((line, index) => {
        const separator = kind === "counter" ? line.lastIndexOf(":") : -1;
        const name = (separator < 0 ? line : line.slice(0, separator)).trim();
        const item = document.createElement("li");
        const label = document.createElement("span");
        const remove = document.createElement("button");
        label.textContent = name;
        item.append(label);
        if (kind === "counter") {
          const count = document.createElement("input");
          count.type = "text";
          count.inputMode = "numeric";
          count.value = separator < 0 ? "1" : line.slice(separator + 1).trim();
          count.setAttribute("aria-label", t("Anzahl für {v0}", {v0: name}));
          count.addEventListener("input", () => {
            const next = entries();
            next[index] = name + ": " + count.value;
            setEntries(next);
          });
          item.append(count);
        }
        remove.type = "button";
        remove.className = "linkish small";
        remove.textContent = t("Entfernen");
        remove.setAttribute("aria-label", t("{v0} entfernen", {v0: name}));
        remove.addEventListener("click", () => {
          setEntries(entries().filter((_, position) => position !== index));
          render();
          search.focus();
        });
        item.append(remove);
        return item;
      }));
    };
    let names = search.dataset.keys.split("\n").filter(Boolean);
    let loaded = !search.dataset.source;
    const suggest = () => {
      const query = normalized(search.value);
      suggestions.replaceChildren(...names.filter(name => normalized(name).includes(query)).slice(0, 40).map(name => new Option(name)));
    };
    search.addEventListener("focus", async () => {
      if (!loaded) {
        try {
          const available = await requestNames();
          names = [...new Set([...names, ...search.dataset.source.split(" ").flatMap(key => available[key] || [])])];
          loaded = true;
        } catch {
          message.textContent = t("Namensvorschläge konnten nicht geladen werden.");
          message.hidden = false;
        }
      }
      suggest();
    });
    search.addEventListener("input", suggest);
    const add = () => {
      const typed = search.value.trim();
      if (!typed) return;
      const name = names.find(option => normalized(option) === normalized(typed)) || typed;
      const current = entries();
      const duplicate = current.some(line => {
        const separator = kind === "counter" ? line.lastIndexOf(":") : -1;
        return normalized(separator < 0 ? line : line.slice(0, separator)) === normalized(name);
      });
      if (kind !== "list" && duplicate) {
        message.textContent = t("Dieser Eintrag ist bereits vorhanden.");
        message.hidden = false;
        return;
      }
      setEntries([...current, kind === "counter" ? name + ": 1" : name]);
      search.value = "";
      message.hidden = true;
      render();
      suggest();
      search.focus();
    };
    container.querySelector(".name-add").addEventListener("click", add);
    search.addEventListener("keydown", event => {
      if (event.key === "Enter") {
        event.preventDefault();
        add();
      }
    });
    container.hidden = false;
    source.classList.add("expert-only");
    source.addEventListener("change", render);
    render();
  }

  all(document, "form[data-option-editor]").forEach(form => {
    const options = all(form, ".opt");
    const groups = all(form, "[data-option-group]");
    const search = form.querySelector("[data-option-search]");
    const category = form.querySelector("[data-option-category]");
    const mode = form.querySelector("[data-option-mode]");
    const onlyChanged = form.querySelector("[data-option-changed]");
    const preview = form.querySelector("[data-editor-preview]");
    const output = preview.querySelector("pre");
    const errors = preview.querySelector("[data-preview-errors]");
    const previewStatus = preview.querySelector("[data-preview-status]");
    const download = preview.querySelector("[data-preview-download]");
    const inputs = fields(form);
    const initial = valuesOf(inputs);
    const starts = new Map(options.map(option => [option, valuesOf(optionInputs(option))]));
    const searchIndex = new Map(options.map(option => [option, normalized([
      option.dataset.optionName, option.dataset.optionKey,
      ...all(option, ".option-description:not(.option-doc-short)").map(doc => doc.textContent)
    ].join(" "))]));
    const storageKey = "hub.settings.draft:" + form.dataset.draftKey;
    const readonly = form.hasAttribute("data-editor-readonly");
    const signature = JSON.stringify(options.map(option => [option.dataset.optionKey,
      option.dataset.optionCurrent, starts.get(option)]));

    if (readonly) options.forEach(option => fields(option).forEach(field => { field.disabled = true; }));
    else if (form.dataset.draftKey) {
      try {
        const draft = JSON.parse(sessionStorage.getItem(storageKey));
        if (draft && draft.initial === initial && draft.signature === signature) {
          inputs.forEach((field, index) => {
            if (checkbox(field)) field.checked = draft.values[index];
            else field.value = draft.values[index];
          });
        }
      } catch {
        // Session storage is optional.
      }
    }

    let namesPromise;
    const requestNames = () => (namesPromise ??= fetch(form.dataset.namesUrl).then(response => {
      if (!response.ok) throw new Error();
      return response.json();
    }).catch(error => {
      namesPromise = null;
      throw error;
    }));
    if (!readonly) all(form, "[data-structured-list]").forEach(list => structuredList(list, requestNames));

    let dirty = false;
    let submitting = false;
    const edited = option => starts.get(option) !== valuesOf(optionInputs(option));
    const syncChanges = () => {
      const changed = [];
      for (const option of options) {
        const data = option.dataset;
        const serverEdit = !!form.dataset.serverDraft &&
          (option.querySelector(".err") || (data.optionSaved ?? data.optionBase) !== data.optionCurrent);
        const unsaved = edited(option) || serverEdit;
        const current = edited(option) ? shownValue(option, data.optionCurrent) : data.optionCurrent;
        const different = current !== data.optionBase;
        option.classList.toggle("is-edited", unsaved);
        option.classList.toggle("changed", different);
        option.querySelector(".edit-flag").hidden = !unsaved;
        option.querySelector("[data-option-base-label]").hidden = !different;
        const reset = option.querySelector("[data-option-reset]");
        if (reset) reset.hidden = !different && !unsaved;
        const rendered = option.querySelector("input[name='_r']");
        if (rendered) rendered.disabled = !unsaved;
        if (!different && !unsaved) continue;
        const row = document.createElement("tr");
        const values = [data.optionName, data.optionBase, current,
          unsaved ? t("Ungespeichert") : data.optionSaved !== undefined ? t("Gespeichert") : ""];
        values.forEach((value, index) => {
          const cell = document.createElement("td");
          cell.dataset.label = [t("Einstellung"), t("Vorher"), t("Jetzt"), t("Status")][index];
          cell.textContent = value;
          if (index === 0 && current !== data.optionAp) {
            const standard = document.createElement("small");
            standard.textContent = t("Spiel-Standard") + " · " + data.optionAp;
            cell.append(standard);
          }
          row.append(cell);
        });
        changed.push(row);
      }
      form.querySelector("[data-option-changes]").replaceChildren(...changed);
      form.querySelector("[data-change-count]").textContent = changed.length;
      form.querySelector("[data-option-change-table]").hidden = !changed.length;
      form.querySelector("[data-option-change-empty]").hidden = !!changed.length;
      dirty = !readonly && (initial !== valuesOf(inputs) || !!form.dataset.serverDraft);
      if (dirty && form.hasAttribute("data-preserve-draft")) form.dataset.dirty = "1";
    };

    let openStates = null;
    const filter = () => {
      const quick = mode.value === "quick";
      const expert = mode.value === "expert";
      const query = quick ? "" : normalized(search.value);
      const changedOnly = !quick && onlyChanged.checked;
      const filtering = quick || query || changedOnly || category?.value;
      form.dataset.editorMode = mode.value;
      if (filtering && !openStates) openStates = new Map(groups.map(group => [group, group.open]));
      let count = 0;
      for (const group of groups) {
        const matchingGroup = quick || !category?.value || category.value === group.dataset.optionGroup;
        let visible = 0;
        all(group, ".opt").forEach(option => {
          const advanced = option.dataset.optionAdvanced === "1";
          const invalid = !!option.querySelector(".err");
          const hasValue = option.dataset.optionCurrent !== option.dataset.optionAp;
          const show = invalid || matchingGroup && (expert || !advanced || hasValue || edited(option)) &&
            (!quick || option.hasAttribute("data-option-quick")) &&
            (!query || searchIndex.get(option).includes(query)) &&
            (!changedOnly || option.classList.contains("changed") || option.classList.contains("is-edited"));
          option.hidden = !show;
          if (show) visible++;
        });
        group.hidden = !visible;
        if (filtering && visible) group.open = true;
        else if (!filtering && openStates) group.open = openStates.get(group);
        count += visible;
      }
      if (!filtering) openStates = null;
      form.querySelector("[data-option-count]").textContent = count + t(" von ") + options.length + t(" Optionen");
      form.querySelector("[data-options-empty]").hidden = count > 0;
    };

    form.addEventListener("click", event => {
      const link = event.target.closest("[data-editor-error-key]");
      if (!link) return;
      const option = options.find(row => row.dataset.optionKey === link.dataset.editorErrorKey);
      if (!option) return;
      event.preventDefault();
      const raw = option.querySelector("input[name^='m.']");
      const usesYaml = raw?.checked || option.dataset.optionAdvanced === "1";
      mode.value = usesYaml ? "expert" : "all";
      search.value = "";
      if (category) category.value = "";
      onlyChanged.checked = false;
      filter();
      option.closest("details.group").open = true;
      const input = option.querySelector(usesYaml ? "textarea[name^='y.'], textarea[name^='o.']" : "[name^='o.']");
      if (input?.closest("details.expert-only")) input.closest("details.expert-only").open = true;
      (option.querySelector("[data-structured-list]:not([hidden]) input") || input)?.focus();
      option.scrollIntoView({block: "center"});
    });

    let timer;
    let previewRequest;
    let lastPayload;
    const queuePreview = () => {
      clearTimeout(timer);
      previewRequest?.abort();
      if (!preview.open) return;
      const payload = new URLSearchParams(new FormData(form));
      payload.set("_action", "preview");
      const encoded = String(payload);
      if (encoded === lastPayload) return;
      download.disabled = true;
      output.hidden = true;
      errors.hidden = true;
      previewStatus.textContent = t("Vorschau wird aktualisiert …");
      timer = setTimeout(async () => {
        const controller = new AbortController();
        previewRequest = controller;
        try {
          const response = await fetch(form.action, {
            method: "POST", body: payload, signal: controller.signal,
            headers: {Accept: "application/json"},
          });
          const data = await response.json();
          if (!("yaml" in data)) throw new Error();
          if (controller.signal.aborted) return;
          lastPayload = encoded;
          errors.replaceChildren(...Object.entries(data.errors).map(([field, error]) => {
            const item = document.createElement("li");
            const option = options.find(row => row.dataset.optionKey === field);
            if (option) {
              const link = document.createElement("a");
              link.href = "#f-" + field;
              link.dataset.editorErrorKey = field;
              link.textContent = option.dataset.optionName + " · " + error;
              item.append(link);
            } else item.textContent = error;
            return item;
          }));
          errors.hidden = !errors.childElementCount;
          output.textContent = data.yaml;
          output.hidden = !data.yaml;
          download.disabled = !data.yaml;
          previewStatus.textContent = data.yaml ? "" : t("Keine gültige YAML: Bitte die markierten Fehler korrigieren.");
        } catch {
          if (!controller.signal.aborted) {
            previewStatus.textContent = t("Vorschau konnte nicht geladen werden. Öffne sie erneut.");
          }
        }
      }, 320);
    };

    preview.addEventListener("toggle", queuePreview);
    search.addEventListener("input", filter);
    category?.addEventListener("change", filter);
    onlyChanged.addEventListener("change", filter);
    mode.addEventListener("change", filter);
    form.querySelector("[data-option-search-clear]").addEventListener("click", () => {
      search.value = "";
      filter();
      search.focus();
    });
    const onEdit = event => {
      if (!event.target.name || event.target.name.startsWith('_')) return;
      syncChanges();
      if (onlyChanged.checked || event.target.closest(".opt")?.hidden) filter();
      if (form.dataset.draftKey) {
        try {
          if (dirty) sessionStorage.setItem(storageKey, JSON.stringify({
            initial, signature, values: inputs.map(valueOf),
          }));
          else sessionStorage.removeItem(storageKey);
        } catch {
          // Fast interactions do not require session storage.
        }
      }
      lastPayload = null;
      queuePreview();
    };
    form.addEventListener("input", onEdit);
    form.addEventListener("change", onEdit);
    form.addEventListener("submit", event => {
      const button = event.submitter;
      if (button?.dataset.confirm && !window.confirm(button.dataset.confirm)) {
        event.preventDefault();
        return;
      }
      if (event.defaultPrevented || button?.value === "download") return;
      if (button?.name === "_reset_option") button.closest(".opt").querySelector("input[name='_r']").disabled = false;
      submitting = true;
      try { sessionStorage.removeItem(storageKey); } catch {}
    });
    form.querySelector(".sticky-save a")?.addEventListener("click", event => {
      if (!dirty) return;
      if (!window.confirm(t("Ungespeicherte Eingaben verwerfen?"))) event.preventDefault();
      else {
        submitting = true;
        try { sessionStorage.removeItem(storageKey); } catch {}
      }
    });
    window.addEventListener("beforeunload", event => {
      if (!dirty || submitting) return;
      event.preventDefault();
      event.returnValue = "";
    });
    syncChanges();
    filter();
    if (preview.open) queuePreview();
  });
})();
