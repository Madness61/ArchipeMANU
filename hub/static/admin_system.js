const backupStatus = document.querySelector("[data-backup-status]");
if (backupStatus) {
  const language = document.documentElement.lang;
  const seconds = window.HUB_I18N.t("Sek.");
  const number = new Intl.NumberFormat(language);
  const date = new Intl.DateTimeFormat(language, { dateStyle: "short", timeStyle: "short" });
  const pollBackup = async () => {
    try {
      const response = await fetch(backupStatus.dataset.backupStatus, {
        headers: { Accept: "application/json" },
      });
      if ([401, 403].includes(response.status)) return;
      if (response.ok && response.headers.get("content-type")?.includes("application/json")) {
        const job = await response.json();
        backupStatus.querySelector("[data-job-label]").textContent = job.label;
        backupStatus.querySelector("[data-job-timing]").textContent =
          job.started ? ` · ${date.format(new Date(job.started))} · ${number.format(job.elapsed)} ${seconds}` : "";
        backupStatus.querySelector("[data-job-error]").textContent = job.message ? ` · ${job.message}` : "";
        if (!job.active) {
          window.location.reload();
          return;
        }
      }
    } catch {
      // The next poll can recover from a temporary connection failure.
    }
    window.setTimeout(pollBackup, 2000);
  };
  window.setTimeout(pollBackup, 1200);
}
