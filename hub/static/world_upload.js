(() => {
  const t = window.HUB_I18N.t;
  const form = document.querySelector("[data-world-upload]");
  if (form) {
    const file = form.elements.apworld;
    const drop = form.querySelector("[data-drop-zone]");
    const message = form.querySelector("[data-upload-message]");
    const button = form.querySelector("button");
    const show = (text, error = false) => {
      message.hidden = false;
      message.classList.toggle("err", error);
      message.textContent = text;
    };
    drop.addEventListener("dragover", event => event.preventDefault());
    drop.addEventListener("drop", event => {
      event.preventDefault();
      if (event.dataTransfer.files.length === 1) file.files = event.dataTransfer.files;
    });
    form.addEventListener("submit", event => {
      event.preventDefault();
      button.disabled = true;
      show(t("Datei wird hochgeladen …"));
      const xhr = new XMLHttpRequest();
      xhr.open("POST", form.action);
      xhr.setRequestHeader("Accept", "application/json");
      xhr.responseType = "json";
      const fail = () => {
        button.disabled = false;
        show(xhr.response?.error || t("Upload fehlgeschlagen. Prüfe die Datei und versuche es erneut."), true);
      };
      xhr.upload.onload = () => show(t("Datei wird geprüft …"));
      xhr.onerror = fail;
      xhr.onload = () => {
        if (xhr.status === 201 && xhr.response?.url) location.assign(xhr.response.url);
        else fail();
      };
      xhr.send(new FormData(form));
    });
  }
  const status = document.querySelector("[data-upload-status]");
  if (!status) return;
  const last = status.querySelector("[data-current-upload-status]");
  const labels = JSON.parse(last.dataset.uploadMessages);
  const feedback = status.querySelector("[data-upload-status-feedback]");
  const message = feedback.querySelector("[data-upload-poll-message]");
  const retry = feedback.querySelector("button");
  const pending = new Set(["queued", "activating", "reading"]);
  const interval = 2000;
  let timer, failures = 0, polls = 0, checking = false;

  function report(text, manual = false) {
    feedback.hidden = false;
    message.textContent = text;
    retry.hidden = !manual;
  }

  function schedule(delay) {
    if (polls >= 150) {
      report(t("Die automatische Statusprüfung ist beendet. Prüfe den Status erneut."), true);
      return;
    }
    timer = setTimeout(poll, delay);
  }

  async function poll() {
    if (checking) return;
    checking = true;
    retry.disabled = true;
    polls++;
    try {
      const response = await fetch(status.dataset.statusUrl, {
        headers: {Accept: "application/json"}, cache: "no-store", signal: AbortSignal.timeout(10000)
      });
      if (response.status === 401) {
        const data = await response.json().catch(() => ({}));
        window.HUB_AUTH_REQUIRED?.(data.login_url);
        report(t("Bitte melde dich erneut an, um den Upload-Status abzurufen."));
        return;
      }
      if (response.status === 403 || response.status === 404) {
        report(response.status === 403 ? t("Du hast keine Berechtigung für diese Aktion.")
          : t("Dieser APWorld-Upload ist nicht mehr verfügbar."));
        return;
      }
      if (response.status === 408 || response.status === 429 || response.status >= 500) throw new Error();
      if (!response.ok) {
        report(t("Der Upload-Status konnte nicht geprüft werden."), true);
        return;
      }
      const {state} = await response.json();
      if (!Object.hasOwn(labels, state)) throw new Error();
      failures = 0;
      feedback.hidden = true;
      if (state !== status.dataset.uploadStatus) {
        if (!pending.has(state) || !pending.has(status.dataset.uploadStatus)) {
          location.reload();
          return;
        }
        status.dataset.uploadStatus = state;
        last.textContent = labels[state];
      }
      if (pending.has(state)) schedule(interval);
    } catch {
      failures++;
      if (failures <= 4) {
        report(t("Letzter bekannter Status. Die Verbindung wird erneut geprüft."));
        schedule(interval * 2 ** (failures - 1));
      } else {
        report(t("Der Upload-Status konnte nicht geprüft werden. Der letzte bekannte Stand bleibt sichtbar."), true);
      }
    } finally {
      checking = false;
      retry.disabled = false;
    }
  }

  retry.addEventListener("click", () => {
    clearTimeout(timer);
    failures = polls = 0;
    poll();
  });
  const state = status.dataset.uploadStatus;
  if (pending.has(state)) schedule(interval);
  else if (state === "review" || state === "failed") {
    feedback.hidden = false;
    message.hidden = true;
    retry.addEventListener("click", () => { message.hidden = false; }, {once: true});
  }
})();
