for (const form of document.querySelectorAll("[data-rom-upload]")) {
  const drop = form.querySelector("[data-rom-drop]");
  const input = form.elements.rom;
  const button = form.querySelector("button");
  const progress = form.querySelector("progress");
  const message = form.querySelector("[data-rom-message]");

  drop.addEventListener("dragover", event => {
    event.preventDefault();
    drop.classList.add("dragging");
  });
  drop.addEventListener("dragleave", () => drop.classList.remove("dragging"));
  drop.addEventListener("drop", event => {
    event.preventDefault();
    drop.classList.remove("dragging");
    if (!button.disabled && event.dataTransfer.files.length === 1) {
      input.files = event.dataTransfer.files;
    }
  });

  form.addEventListener("submit", event => {
    event.preventDefault();
    const data = new FormData(form);
    const upload = new XMLHttpRequest();
    button.disabled = true;
    progress.hidden = false;
    progress.removeAttribute("value");
    message.textContent = "";
    const failed = error => {
      button.disabled = false;
      progress.hidden = true;
      message.textContent = error || form.dataset.error;
    };
    upload.upload.addEventListener("progress", update => {
      if (update.lengthComputable) {
        progress.max = update.total;
        progress.value = update.loaded;
      }
    });
    upload.upload.addEventListener("load", () => {
      progress.removeAttribute("value");
      message.textContent = form.dataset.checking;
    });
    upload.addEventListener("error", () => failed());
    upload.addEventListener("load", () => {
      if (upload.status === 200 && upload.response?.redirect) {
        const destination = new URL(upload.response.redirect, location.href);
        if (destination.pathname === location.pathname && destination.search === location.search) {
          history.replaceState(null, "", destination);
          location.reload();
        } else {
          location.assign(destination);
        }
      } else {
        failed(upload.response?.error);
      }
    });
    upload.open("POST", form.action);
    upload.responseType = "json";
    upload.setRequestHeader("Accept", "application/json");
    upload.send(data);
  });
}
