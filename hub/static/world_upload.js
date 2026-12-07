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
  if (!status || !["queued", "activating", "reading", "review"].includes(status.dataset.uploadStatus)) return;
  const poll = async () => {
    try {
      const response = await fetch(status.dataset.statusUrl, {
        headers: {Accept: "application/json"}, cache: "no-store"
      });
      if (!response.ok) return;
      if ((await response.json()).state !== status.dataset.uploadStatus) {
        location.reload();
        return;
      }
    } catch {
      // Retry transient network failures.
    }
    setTimeout(poll, status.dataset.uploadStatus === "review" ? 8000 : 2000);
  };
  setTimeout(poll, 2000);
})();
